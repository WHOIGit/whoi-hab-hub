import datetime
import hashlib
import json
import urllib.parse
from dateutil.relativedelta import relativedelta
from collections import OrderedDict
from functools import cached_property
from opensearchpy import OpenSearch, RequestsHttpConnection, helpers
from requests_aws4auth import AWS4Auth

from django.conf import settings
from django.contrib.gis.geos import Point
from django.core.exceptions import ImproperlyConfigured
from django.core.cache import cache
from django.db.models import Q
from django.urls import reverse
from rest_framework import status, viewsets
from rest_framework.decorators import action

# from rest_framework.reverse import reverse
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework_gis.fields import GeometryField
from .mixins import ScoresFiltersMixin
from .paginators import BinsPagination
from .renderers import BinsCSVRenderer
from .schema import (
    BIN_LOCATIONS_SCHEMA,
    BINS_SCHEMA,
    FIXED_METRICS_SCHEMA,
    SPATIAL_GRID_SCHEMA,
    SPECIES_SCORES_SCHEMA,
)
from ..models import Dataset
from ..api.cache_utils import create_cache_key
from ..opensearch import (
    ANNOTATIONS_INDEX_NAME,
    ANNOTATION_STATUSES,
    IMAGE_MIN_SCORE,
    SCORES_INDEX_NAME,
    SUMMARY_INDEX_NAME,
    BIN_RESULT_SCRIPT,
    GRID_INIT_SCRIPT,
    GRID_MAP_SCRIPT,
    GRID_COMBINE_SCRIPT,
    GRID_REDUCE_SCRIPT,
    TAG_SEPARATOR,
    label_species,
)
from habhub.core.constants import API_URL
from habhub.core.models import MapBookmark, TargetSpecies, Metric


def connect_opensearch():
    # Connect to the OPENSEARCH_HOST cluster. Requests are signed with the
    # OPENSEARCH_AWS_* keys when they're set, see config/settings/base.py
    if not settings.OPENSEARCH_HOST:
        raise ImproperlyConfigured("Set OPENSEARCH_HOST in the environment")
    awsauth = None
    if settings.OPENSEARCH_AWS_ACCESS_KEY_ID:
        awsauth = AWS4Auth(
            settings.OPENSEARCH_AWS_ACCESS_KEY_ID,
            settings.OPENSEARCH_AWS_SECRET_ACCESS_KEY,
            settings.OPENSEARCH_AWS_REGION,
            "es",
        )

    # Creating the client doesn't make a request, connection and permission
    # errors are raised by the first search and handled by the views
    return OpenSearch(
        hosts=[{"host": settings.OPENSEARCH_HOST, "port": settings.OPENSEARCH_PORT}],
        http_auth=awsauth,
        use_ssl=settings.OPENSEARCH_USE_SSL,
        verify_certs=True,
        connection_class=RequestsHttpConnection,
        pool_maxsize=20,
        timeout=20,
        # gzip requests/responses, the spatial grid responses are several MB
        http_compress=True,
    )


def bookmark_query_params(bookmark):
    # the IFCB query params for a MapBookmark's map filters
    start_date, end_date = bookmark.get_date_range()
    # skip species that have been removed from the TargetSpecies since the
    # bookmark was saved
    target_species = set(TargetSpecies.objects.values_list("species_id", flat=True))
    species = [species for species in bookmark.species if species in target_species]
    if bookmark.species and not species:
        raise ValidationError(
            {"bookmark": f"None of the bookmark's species are TargetSpecies: {', '.join(bookmark.species)}"}
        )

    params = {
        "start_date": start_date.date().isoformat(),
        "end_date": end_date.date().isoformat(),
        "seasonal": "true" if bookmark.seasonal else "false",
        "exclude_month_range": "true" if bookmark.exclude_month_range else "false",
        "agreement": bookmark.agreement,
    }
    if species:
        params["species"] = ",".join(species)
    # the map view, older bookmarks don't have one and return every location
    if bookmark.bbox_sw and bookmark.bbox_ne:
        params["bbox_sw"] = ",".join(str(value) for value in bookmark.bbox_sw)
        params["bbox_ne"] = ",".join(str(value) for value in bookmark.bbox_ne)
    return params


# mixin for list views that take a "bookmark" param (MapBookmark id) to filter by
# the bookmark's date range, seasonal, species, agreement and map view bounding box.
# Other query params override the bookmark's. Detail views ignore the bookmark.
class BookmarkFiltersMixin:
    # query params that select a page, not which results are returned
    page_params = ("page", "page_size")
    # bookmark filters the view doesn't use
    ignored_bookmark_params = ()

    @cached_property
    def bookmark(self):
        # the MapBookmark for the bookmark param, None if it isn't set
        bookmark_id = self.request.query_params.get("bookmark", None)
        if not bookmark_id:
            return None
        try:
            return MapBookmark.objects.get(pk=int(bookmark_id))
        except (MapBookmark.DoesNotExist, ValueError):
            raise NotFound(f"Bookmark not found: {bookmark_id}")

    @cached_property
    def query_params(self):
        # the request's query params, added to the bookmark's if the bookmark
        # param is set
        if getattr(self, "action", None) != "list" or not self.bookmark:
            return self.request.query_params
        params = {
            key: value
            for key, value in bookmark_query_params(self.bookmark).items()
            if key not in self.ignored_bookmark_params
        }
        params.update(
            (key, value)
            for key, value in self.request.query_params.items()
            if key != "bookmark"
        )
        return params

    def get_filters(self):
        # the query params that filter the results, after the bookmark is applied
        return {
            key: value
            for key, value in self.query_params.items()
            if key not in self.page_params
        }


# EcoTaxa annotations from the "ecotaxa-annotations" index.
# The "annotation_status" param filters them: validated, dubious or both (default).
# List views take "annotated=true" to only return Bins or images annotated as the
# species, see annotated_images_filter() and AnnotatedBinsMixin.
class AnnotationsMixin:
    # a Bin has a few thousand images at most
    annotations_limit = 10000
    # max values in an Opensearch terms query (index.max_terms_count)
    max_annotated_values = 65536
    annotated_page_size = 10000

    def annotated_only(self):
        param = self.query_params.get("annotated", "false")
        if param not in ("true", "false"):
            raise ValidationError({"annotated": "Use true or false"})
        return param == "true"

    def annotation_keys(self, fields, extra_filters=None):
        """
        Every unique combination of the annotation fields ({name: field}) for the
        annotations matching the request's date range, dataset, bounding box and
        annotation_status filters, as {name: value} dicts.
        """
        query = self.handle_query_param_filters()["query"]["bool"]
        # the annotations index has the same sampleTime/datasetId/point fields, but
        # the species/model/score filters are for the classifier results
        filters = [
            clause
            for clause in query["must"]
            if not {"species", "modelId"} & clause.get("terms", {}).keys()
            and "score" not in clause.get("range", {})
        ]
        if query.get("filter"):
            filters.append(query["filter"])
        filters.append({"terms": {"status": self.get_annotation_statuses()}})
        filters.extend(extra_filters or [])

        composite = {
            "size": self.annotated_page_size,
            "sources": [{name: {"terms": {"field": field}}} for name, field in fields.items()],
        }
        body = {
            "size": 0,
            "query": {"bool": {"filter": filters}},
            "aggs": {"values": {"composite": composite}},
        }
        os_client = connect_opensearch()
        keys = []
        # page through the unique values
        while True:
            response = os_client.search(
                index=ANNOTATIONS_INDEX_NAME, body=body, ignore_unavailable=True, request_timeout=60
            )
            results = response.get("aggregations", {}).get("values", {})
            buckets = results.get("buckets", [])
            keys.extend(bucket["key"] for bucket in buckets)
            if len(keys) > self.max_annotated_values:
                raise ValidationError(
                    {"annotated": "Too many annotated results, use a shorter date range or smaller area"}
                )
            if len(buckets) < self.annotated_page_size or not results.get("after_key"):
                break
            composite["after"] = results["after_key"]
        return keys

    def annotated_images_filter(self):
        """
        Query for the image score records whose image is annotated as the record's
        species, for the annotations matching the request's date range, dataset,
        bounding box and annotation_status filters. A tagged label like
        "Karenia_TAG_2cell" counts as its species. None if the "annotated" param
        isn't set.
        """
        if not self.annotated_only():
            return None
        species_param = self.query_params.get("species")
        species_ids = (
            sorted({label_species(s.strip()) for s in species_param.split(",") if s.strip()})
            if species_param
            # annotations of taxa that aren't a TargetSpecies have no species
            else None
        )
        keys = self.annotation_keys(
            {"image": "imagePid", "species": "species"},
            [{"terms": {"species": species_ids}} if species_ids else {"exists": {"field": "species"}}],
        )
        species_images = {}
        for key in keys:
            species_images.setdefault(key["species"], []).append(key["image"])
        return {
            "bool": {
                "should": [
                    {
                        "bool": {
                            "filter": [
                                {"terms": {"imagePid": images}},
                                {
                                    "bool": {
                                        "should": [
                                            {"term": {"species": species}},
                                            {"prefix": {"species": species + TAG_SEPARATOR}},
                                        ],
                                        "minimum_should_match": 1,
                                    }
                                },
                            ]
                        }
                    }
                    for species, images in sorted(species_images.items())
                ],
                # no annotations matches nothing
                "minimum_should_match": 1,
            }
        }

    def get_annotation_statuses(self):
        param = self.request.query_params.get("annotation_status")
        if not param:
            return list(ANNOTATION_STATUSES)
        statuses = [status.strip() for status in param.split(",") if status.strip()]
        unknown = [status for status in statuses if status not in ANNOTATION_STATUSES]
        if unknown or not statuses:
            raise ValidationError(
                {"annotation_status": f"Use {' or '.join(ANNOTATION_STATUSES)}, comma separated"}
            )
        return statuses

    def fetch_annotations(self, bin_pid, image_pids=None, species=None):
        """The annotations of a Bin's images, ordered by image number."""
        filters = [
            {"term": {"binPid": bin_pid}},
            {"terms": {"status": self.get_annotation_statuses()}},
        ]
        if image_pids is not None:
            filters.append({"terms": {"imagePid": list(image_pids)}})
        if species:
            filters.append({"term": {"species": species}})
        response = connect_opensearch().search(
            index=ANNOTATIONS_INDEX_NAME,
            body={
                "size": self.annotations_limit,
                "query": {"bool": {"filter": filters}},
                "sort": [{"imageNumber": "asc"}, {"projectId": "asc"}],
            },
            # no annotations until the index is created by the first sync
            ignore_unavailable=True,
            request_timeout=30,
        )
        return [self.format_annotation(hit["_source"]) for hit in response["hits"]["hits"]]

    def format_annotation(self, source):
        return OrderedDict(
            image_pid=source["imagePid"],
            dataset_id=source.get("datasetId"),
            status=source["status"],
            species=source.get("species"),
            taxon_id=source.get("taxonId"),
            taxon_name=source.get("taxonName"),
            taxon_lineage=source.get("taxonLineage", []),
            annotated_at=source.get("annotatedAt"),
            ecotaxa_project_id=source.get("projectId"),
            ecotaxa_object_id=source.get("objectId"),
        )

    def try_fetch_annotations(self, *args, **kwargs):
        # the annotations are extra information, return None instead of failing
        # the Bin's response if they can't be fetched
        try:
            return self.fetch_annotations(*args, **kwargs)
        except ValidationError:
            raise
        except Exception as err:
            print("Annotations error", err)
            return None

    @staticmethod
    def count_annotations(annotations, species=None):
        counts = OrderedDict((status, 0) for status in ANNOTATION_STATUSES)
        for annotation in annotations:
            if species is None or annotation["species"] == species:
                counts[annotation["status"]] += 1
        return counts


# API view to return base species score resutls from AWS Opensearch. Takes the
# BookmarkFiltersMixin "bookmark" param.
@SPECIES_SCORES_SCHEMA
class SpeciesScoresIndexViewSet(BookmarkFiltersMixin, ScoresFiltersMixin, AnnotationsMixin, viewsets.ViewSet):
    # Pages through the image score documents with Opensearch search_after.
    # The sort needs a unique key so a page can end in the middle of a Bin: Bins
    # have thousands of documents with the same sampleTime, one per image per model.
    # The cursor params are the sort values of the last ("search_after") or first
    # ("search_before") document of the current page, comma separated.
    index_name = SCORES_INDEX_NAME
    # the cursors select a page too
    page_params = ("page", "page_size", "search_after", "search_before")
    # model agreement only applies to the Bin results, this returns every model's
    # records
    ignored_bookmark_params = ("agreement",)
    # records per page, set with the page_size param. Opensearch can't return more
    # than its max_result_window (10,000) documents per search
    default_page_size = 1000
    max_page_size = 10000
    sort_fields = ("sampleTime", "imagePid", "modelId")

    def parse_cursor(self, param):
        value = self.request.query_params.get(param, None)
        if value is None:
            return None
        cursor = value.split(",")
        if len(cursor) != len(self.sort_fields) or not all(cursor):
            raise ValidationError(
                {param: "Invalid cursor, use the next/previous links from the last response"}
            )
        return cursor

    def page_link(self, base_params, **params):
        relative_link = reverse("api_v2:ifcb-species-scores-list")
        return f"{API_URL}{relative_link}?{urllib.parse.urlencode(dict(base_params, **params))}"

    def list(self, request):
        search_after = self.parse_cursor("search_after")
        search_before = self.parse_cursor("search_before")
        if search_after and search_before:
            raise ValidationError("Use search_after or search_before, not both")
        try:
            current_page = max(int(request.query_params.get("page", 1)), 1)
        except ValueError:
            raise ValidationError({"page": "Must be a number"})
        try:
            page_size = int(request.query_params.get("page_size", self.default_page_size))
        except ValueError:
            raise ValidationError({"page_size": "Must be a number"})
        if not 1 <= page_size <= self.max_page_size:
            raise ValidationError(
                {"page_size": f"Must be between 1 and {self.max_page_size}"}
            )

        query = self.handle_query_param_filters()
        # only the images annotated as the record's species
        try:
            annotated = self.annotated_images_filter()
        except ValidationError:
            raise
        except Exception as err:
            print("Annotations error", err)
            return Response(
                {"statusCode": 502, "body": "Error Running Query"},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        if annotated:
            query["query"]["bool"]["must"].append(annotated)
        # search_before pages backwards: search in reverse order after the first
        # document of the current page, then reverse the results
        order = "desc" if search_before else "asc"
        query["sort"] = [{field: {"order": order}} for field in self.sort_fields]
        query["size"] = page_size
        query.pop("search_after", None)
        if search_after or search_before:
            query["search_after"] = search_after or search_before

        try:
            response = connect_opensearch().search(body=query, index=self.index_name)
        except Exception as err:
            print("Search error", err)
            return Response(
                {"statusCode": 502, "body": "Error Running Query"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        results = response["hits"]["hits"]
        if search_before:
            results.reverse()
        total_hits = response["hits"]["total"]["value"]

        # query params for the next/previous links, without the cursor
        base_params = {
            key: value
            for key, value in request.query_params.items()
            if key not in ("search_after", "search_before", "page")
        }

        def cursor(hit):
            return ",".join(str(value) for value in hit["sort"])

        next_link = None
        prev_link = None
        if results:
            # a full page could be followed by more, an empty next page just
            # returns no results. Paging backwards always has a next page.
            if search_before or len(results) == page_size:
                next_link = self.page_link(
                    base_params, search_after=cursor(results[-1]), page=current_page + 1
                )
            if current_page == 2:
                prev_link = self.page_link(base_params)
            elif current_page > 2:
                prev_link = self.page_link(
                    base_params, search_before=cursor(results[0]), page=current_page - 1
                )

        data = {
            "links": {
                "next": next_link,
                "previous": prev_link,
            },
            "totalHits": total_hits,
            "page": current_page,
            "pageSize": page_size,
        }
        if self.bookmark:
            # the filters the bookmark set, after any query params overrides
            data["bookmark"] = self.bookmark.id
            data["filters"] = self.get_filters()
        data["results"] = results
        return Response(data)


# API view to return species scorer resutls from AWS Opensearch
@FIXED_METRICS_SCHEMA
class IfcbFixedMetricsViewSet(ScoresFiltersMixin, viewsets.ViewSet):
    def list(self, request):
        os_client = connect_opensearch()
        index_name = SCORES_INDEX_NAME

        # validate we have a dataset and species
        dataset_id = self.request.query_params.get("dataset_id", None)
        species = self.request.query_params.get("species", None)

        missing_params = [
            name
            for name, value in (("dataset_id", dataset_id), ("species", species))
            if not value
        ]
        if missing_params:
            return Response(
                {
                    "statusCode": 400,
                    "body": f"Missing required parameter(s): {', '.join(missing_params)}",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        species_list = species.split(",")

        # get the Dataset
        dataset = Dataset.objects.filter(dashboard_id_name=dataset_id).first()
        if not dataset:
            return Response(
                {
                    "statusCode": 404,
                    "body": f"Dataset not found: {dataset_id}",
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        # build the query
        query = self.handle_query_param_filters()
        # add aggregation, bucket by species first so each species gets its own bin counts
        agg = {
            "species-agg": {
                "terms": {"field": "species", "size": len(species_list)},
                "aggs": {
                    "bin-agg": {
                        "terms": {"field": "binPid", "size": 10000},
                        "aggs": {
                            "mlAnalyzed": {"max": {"field": "mlAnalyzed"}},
                            "hits": {
                                "top_hits": {
                                    "_source": ["sampleTime", "mlAnalyzed", "point"],
                                    "size": 1,
                                }
                            },
                        },
                    },
                },
            },
        }

        # working example with script
        """
        agg = {
            "bin-agg": {
                "terms": {"field": "binPid", "size": 10000},
                "aggs": {
                    "mlAnalyzed": {"max": {"field": "mlAnalyzed"}},
                    "cell-concentration": {
                        "bucket_script": {
                            "buckets_path": {
                                "binCount": "_count",
                                "mlAnalyzed": "mlAnalyzed",
                            },
                            "script": "Math.round(params.binCount / params.mlAnalyzed * 1000)/1",
                        }
                    },
                },
            },
        }
        """
        query["aggs"] = agg
        # set size
        query["size"] = 0
        print(query)
        try:
            # search the DB
            response = os_client.search(body=query, index=index_name)

        except Exception as err:
            print(err)
            return Response(
                {
                    "statusCode": 400,
                    "body": "Error Running Query",
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        species_buckets = {
            bucket["key"]: bucket["bin-agg"]["buckets"]
            for bucket in response["aggregations"]["species-agg"]["buckets"]
        }

        # parse OpenSearch response
        timeseries_data = []
        for species in species_list:
            species_item = {
                "species": species,
                "species_display": species.replace("_", " "),
            }
            timeseries_data.append(species_item)

            data = []
            for item in species_buckets.get(species, []):
                os_data = item["hits"]["hits"]["hits"][0]["_source"]
                print(os_data)
                data_item = {
                    "bin_pid": item["key"],
                    "sample_time": os_data["sampleTime"],
                    "point": os_data["point"],
                }
                metrics = []
                cell_concentration = {
                    "metricId": "cell_concentration",
                    "metricName": "Cell Concentration",
                    "value": round(
                        item["doc_count"] / item["mlAnalyzed"]["value"] * 1000
                    ),
                    "units": "cells/L",
                }
                metrics.append(cell_concentration)
                data_item["metrics"] = metrics

                data.append(data_item)

            species_item["data"] = data

        # build the GeoJSON response
        geojson = OrderedDict()
        # required type attribute
        # must be "Feature" according to GeoJSON spec
        geojson["id"] = dataset.id
        geojson["type"] = "Feature"
        geo_field = GeometryField()
        geojson["geometry"] = geo_field.to_representation(dataset.geom)
        # set GeoJSON properties
        properties = OrderedDict()
        properties["timeseries_data"] = timeseries_data

        print(geojson)
        """
        for k, v in data.items():
            if k != "features":
                metadata[k] = data[k]
        """
        # required features attribute
        # MUST be present in output according to GeoJSON spec
        geojson["properties"] = properties

        return Response(geojson)


GEOHASH_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"


def encode_geohash(lat, lng, precision=5):
    # pure Python equivalent of PostGIS ST_GeoHash() so grid square IDs match the
    # v1 "ifcb-spatial-grid" endpoint
    lat_range = [-90.0, 90.0]
    lng_range = [-180.0, 180.0]
    geohash = []
    bits = 0
    bit_count = 0
    is_lng = True

    while len(geohash) < precision:
        value_range, value = (lng_range, lng) if is_lng else (lat_range, lat)
        mid = (value_range[0] + value_range[1]) / 2
        if value >= mid:
            bits = (bits << 1) | 1
            value_range[0] = mid
        else:
            bits = bits << 1
            value_range[1] = mid

        is_lng = not is_lng
        bit_count += 1
        if bit_count == 5:
            geohash.append(GEOHASH_BASE32[bits])
            bits = 0
            bit_count = 0

    return "".join(geohash)


def decode_geohash_center(geohash):
    # return the (lat, lng) center point of a Geohash cell, None if it's invalid
    lat_range = [-90.0, 90.0]
    lng_range = [-180.0, 180.0]
    is_lng = True

    for char in geohash:
        if char not in GEOHASH_BASE32:
            return None
        bits = GEOHASH_BASE32.index(char)
        for shift in range(4, -1, -1):
            value_range = lng_range if is_lng else lat_range
            mid = (value_range[0] + value_range[1]) / 2
            if bits >> shift & 1:
                value_range[0] = mid
            else:
                value_range[1] = mid
            is_lng = not is_lng

    return (lat_range[0] + lat_range[1]) / 2, (lng_range[0] + lng_range[1]) / 2


def snap_to_grid(value, grid_level):
    # same rounding as PostGIS ST_SnapToGrid()
    return round(value / grid_level) * grid_level


# Query param options and Opensearch queries shared by the v2 views that use the
# per-Bin "bin-species-summary" index. The model agreement is checked image by image:
# an image counts for a species if enough of the ML models run on the Bin classified
# it as that species, set by the `agreement` param:
#   any:      at least one model
#   majority: at least half of the models (default)
#   strict:   at least 80% of the models
# A single model run on a Bin counts for all three. The cell concentration is the
# number of images that count / mL analyzed. A model only finds an image if its score
# is >= the species' TargetSpecies.autoclass_threshold (or the `score_gte` param),
# with a minimum of IMAGE_MIN_SCORE (0.5).
# The number of models that agreed/ran is returned with the results so clients can
# show lower confidence data. The model agreement rule is in Opensearch scripts, see
# binResult() in ifcb_datasets/opensearch.py.
class ModelAgreementMixin(ScoresFiltersMixin):
    agreement_options = ("any", "majority", "strict")
    default_agreement = "majority"
    # number of documents to return per page, max allowed by Opensearch
    bins_page_size = 10000
    cache_timeout = 60 * 60

    def get_options(self, filter_species=True):
        # parse the query params for the model agreement and species.
        # filter_species=False ignores the species param, for views that read it
        # themselves
        query_params = self.query_params

        agreement = query_params.get("agreement", self.default_agreement)
        if agreement not in self.agreement_options:
            raise ValidationError(
                {"agreement": f"Must be one of: {', '.join(self.agreement_options)}"}
            )

        species_param = query_params.get("species", None) if filter_species else None
        species_list = list(
            TargetSpecies.objects.values_list(
                "species_id", "display_name", "autoclass_threshold"
            )
        )
        if species_param:
            # comma separated TargetSpecies species_ids
            requested_species = [s.strip() for s in species_param.split(",") if s.strip()]
            unknown = [
                s for s in requested_species if s not in {species[0] for species in species_list}
            ]
            if unknown:
                raise ValidationError(
                    {"species": f"Unknown species: {', '.join(unknown)}. Use TargetSpecies species IDs"}
                )
            species_list = [s for s in species_list if s[0] in requested_species]

        # score threshold for each species, the score_gte param overrides the
        # TargetSpecies thresholds for all species
        try:
            score_gte = float(query_params["score_gte"])
        except (KeyError, ValueError):
            score_gte = None
        # only images with a score >= IMAGE_MIN_SCORE are stored for the model
        # agreement, so lower thresholds are raised to it
        score_thresholds = {
            species_id: max(
                score_gte if score_gte is not None else float(threshold),
                IMAGE_MIN_SCORE,
            )
            for species_id, _, threshold in species_list
        }

        model_param = query_params.get("model_id", None)

        metric = Metric.objects.filter(metric_id="cell_concentration").first()

        return {
            "agreement": agreement,
            "species_ids": [species_id for species_id, _, _ in species_list],
            "species_display": {
                species_id: display for species_id, display, _ in species_list
            },
            "score_thresholds": score_thresholds,
            "model_list": model_param.split(",") if model_param else None,
            "metric_name": metric.name if metric else "Cell Concentration",
            "metric_units": metric.units if metric else "cells/L",
        }

    def search_all(self, os_client, index, query):
        # use search_after to page through all results. filter_path only returns
        # the fields needed to keep the response small
        query = dict(query, size=self.bins_page_size, track_total_hits=False)
        hits = []
        while True:
            response = os_client.search(
                body=query,
                index=index,
                request_timeout=60,
                filter_path="hits.hits.sort,hits.hits.fields",
            )
            page = response.get("hits", {}).get("hits", [])
            hits.extend(page)

            if len(page) < self.bins_page_size:
                return hits
            query["search_after"] = page[-1]["sort"]

    def get_bool_query(self, extra_filters=None):
        # Opensearch bool query for the Bins matching the query params
        query = self.handle_query_param_filters()
        # species/model/score are image level filters that don't exist in the summary
        # indexes. Every Bin in the date range is returned so Bins without the species
        # still count as 0, matching the v1 endpoint.
        must = [
            clause
            for clause in query["query"]["bool"]["must"]
            if not {"species", "modelId"} & clause.get("terms", {}).keys()
            and "score" not in clause.get("range", {})
        ] + (extra_filters or [])
        return dict(query["query"]["bool"], must=must)

    def get_script_params(self, options, annotated=True):
        # params for binResult() in ifcb_datasets/opensearch.py
        params = {
            "species": options["species_ids"],
            "minBuckets": {
                species: round(threshold * 100)
                for species, threshold in options["score_thresholds"].items()
            },
            "agreement": options["agreement"],
        }
        # script params can't contain nulls, so only add the model filter if it's set
        if options["model_list"]:
            params["models"] = options["model_list"]
        if options.get("model_counts"):
            params["modelCounts"] = True
        return params

    def fetch_bins(self, options, extra_filters=None, bool_query=None, include_images=False):
        # return all Bins matching the query params (or bool_query) with their
        # species results, calculated in Opensearch by binResult(). A bool_query
        # doesn't use the "annotated" param, see AnnotatedBinsMixin
        params = self.get_script_params(options, annotated=bool_query is None)
        if include_images:
            params["includeImages"] = True
        query = {
            "query": {"bool": bool_query or self.get_bool_query(extra_filters)},
            "sort": [{"binPid": "asc"}],
            "_source": False,
            "docvalue_fields": [
                "binPid",
                "datasetId",
                "mlAnalyzed",
                "modelIds",
                "point",
                {"field": "sampleTime", "format": "strict_date_time_no_millis"},
            ],
            "script_fields": {
                "binResult": {
                    "script": {"source": BIN_RESULT_SCRIPT, "params": params}
                }
            },
        }
        hits = self.search_all(connect_opensearch(), SUMMARY_INDEX_NAME, query)

        bins = []
        for hit in hits:
            fields = hit["fields"]
            result = fields["binResult"][0]
            # skip Bins that can't be placed on the grid or have no volume
            if not result:
                continue
            # geo_point doc values are "lat, lon" strings
            lat, lng = (float(value) for value in fields["point"][0].split(","))
            bins.append(
                {
                    "binPid": fields["binPid"][0],
                    "datasetId": fields.get("datasetId", [None])[0],
                    "sampleTime": fields["sampleTime"][0],
                    "point": [lng, lat],
                    # doc values are float32, round to the original mL value
                    "mlAnalyzed": round(fields["mlAnalyzed"][0], 6),
                    "modelIds": fields.get("modelIds", []),
                    "modelsRun": result["modelsRun"],
                    "modelsRequired": result["modelsRequired"],
                    "species": result["species"],
                }
            )
        return bins

    def format_score_thresholds(self, options):
        # list instead of a dict so the camelCase renderer doesn't change the species IDs
        return [
            {"species": species, "score_threshold": threshold}
            for species, threshold in options["score_thresholds"].items()
        ]

    def error_response(self, err):
        # invalid params raised while querying keep their own status, ex: 400
        if isinstance(err, APIException):
            raise err
        print(err)
        return Response(
            {
                "statusCode": 400,
                "body": "Error Running Query",
            },
            status=status.HTTP_502_BAD_GATEWAY,
        )


# Views that query the Bin summary index: "annotated=true" limits the Bins to
# those with EcoTaxa annotations of the requested species, so the results are the
# ones human observers confirmed. A Bin only counts for the species it's annotated
# as: Bins without annotations of a requested species are skipped, and each Bin's
# results only include the requested species it is annotated as. Annotations of
# taxa that aren't a TargetSpecies don't count. Goes before ModelAgreementMixin in
# the bases.
class AnnotatedBinsMixin(AnnotationsMixin):
    @cached_property
    def annotated_bin_species(self):
        """
        {binPid: [species IDs]} of the annotated Bins and the requested species
        they're annotated as, None if the "annotated" param isn't set.
        """
        if not self.annotated_only():
            return None
        species_ids = self.get_options()["species_ids"]
        keys = self.annotation_keys(
            {"bin": "binPid", "species": "species"},
            [{"terms": {"species": species_ids}}],
        )
        bin_species = {}
        for key in keys:
            bin_species.setdefault(key["bin"], []).append(key["species"])
        return bin_species

    @cached_property
    def annotated_bins_filter(self):
        # looked up once per request, the views can build several queries
        bin_species = self.annotated_bin_species
        return None if bin_species is None else {"terms": {"binPid": list(bin_species)}}

    def get_bool_query(self, extra_filters=None):
        if self.annotated_bins_filter:
            extra_filters = [*(extra_filters or []), self.annotated_bins_filter]
        return super().get_bool_query(extra_filters)

    def get_script_params(self, options, annotated=True):
        # annotated=False for queries that don't use the "annotated" param, ex: a
        # Bin by pid
        params = super().get_script_params(options)
        if annotated and self.annotated_bin_species is not None:
            params["annotatedSpecies"] = self.annotated_bin_species
        return params


# Bin results as GeoJSON Features with each species' cell concentration, shared by
# the ifcb-bins views and the spatial grid detail view. format=csv returns the Bins
# as CSV (BinsCSVRenderer), and model_counts=true adds each model's counts and the
# counts for each agreement level to the species results. Goes before
# ModelAgreementMixin in the bases.
class BinFeaturesMixin:
    renderer_classes = [*api_settings.DEFAULT_RENDERER_CLASSES, BinsCSVRenderer]

    def get_options(self, filter_species=True):
        options = super().get_options(filter_species)
        # model_counts=true adds each model's counts and the counts for each
        # agreement level to the species results
        param = self.query_params.get("model_counts", "false")
        if param not in ("true", "false"):
            raise ValidationError({"model_counts": "Use true or false"})
        options["model_counts"] = param == "true"
        return options

    def is_csv(self):
        renderer = getattr(self.request, "accepted_renderer", None)
        return getattr(renderer, "format", None) == BinsCSVRenderer.format

    def get_datasets(self):
        # HABhub Datasets by IFCB Dashboard ID
        return {dataset.dashboard_id_name: dataset for dataset in Dataset.objects.all()}

    @staticmethod
    def format_model_counts(result):
        # binResult() modelCounts/agreementCounts of a species. Lists instead of
        # dicts so the camelCase renderer doesn't change the model IDs
        return {
            "model_counts": [
                {"model_id": model, "image_count": image_count, "cell_count": cell_count}
                for model, image_count, cell_count in result["modelCounts"]
            ],
            "agreement_counts": {
                level: {"image_count": counts[0], "cell_count": counts[1]}
                for level, counts in result["agreementCounts"].items()
            },
        }

    def build_feature(self, bin_data, options, datasets, images=None):
        # GeoJSON Feature for a Bin, image_numbers are only included in the detail view
        dataset = datasets.get(bin_data["datasetId"])
        cell_concentration_data = []
        for species in options["species_ids"]:
            result = bin_data["species"].get(species)
            # with "annotated=true", the species the Bin isn't annotated as
            if result is None:
                continue
            species_data = {
                "species": species,
                "cell_concentration": result["value"],
                "image_count": result["imageCount"],
                # images with a tagged label like "_TAG_3cell" count as several cells
                "cell_count": result["cellCount"],
                "models_agreed": result["modelsAgreed"],
            }
            if "modelCounts" in result:
                species_data.update(self.format_model_counts(result))
            if images is not None:
                species_data["image_numbers"] = images.get(species, [])
            cell_concentration_data.append(species_data)

        feature = OrderedDict()
        feature["id"] = bin_data["binPid"]
        # required type attribute
        # must be "Feature" according to GeoJSON spec
        feature["type"] = "Feature"
        lng, lat = bin_data["point"]
        feature["geometry"] = GeometryField().to_representation(
            Point(lng, lat, srid=4326)
        )
        properties = OrderedDict()
        properties["pid"] = bin_data["binPid"]
        # HABhub Dataset id like v1, None if the Dataset isn't in the HABhub database
        properties["dataset"] = dataset.id if dataset else None
        properties["dataset_id"] = bin_data["datasetId"]
        properties["sample_time"] = bin_data["sampleTime"]
        properties["ml_analyzed"] = bin_data["mlAnalyzed"]
        properties["model_ids"] = bin_data["modelIds"]
        properties["models_run"] = bin_data["modelsRun"]
        properties["models_required"] = bin_data["modelsRequired"]
        properties["species_found"] = [
            data["species"] for data in cell_concentration_data if data["cell_concentration"]
        ]
        properties["cell_concentration_data"] = cell_concentration_data
        feature["properties"] = properties
        return feature


# API view to return spatial grid of species cell concentrations from AWS Opensearch.
# Matches the response format of the v1 "ifcb-spatial-grid" endpoint, with the model
# agreement options from ModelAgreementMixin. The list view aggregates the Bins into
# grid squares in Opensearch, the detail view gets each Bin in the grid square.
# The detail view takes the BinFeaturesMixin "model_counts" param, and "format=csv"
# returns the grid square's Bins in the same CSV format as the ifcb-bins list.
@SPATIAL_GRID_SCHEMA
class IfcbSpatialGridViewSet(BinFeaturesMixin, AnnotatedBinsMixin, ModelAgreementMixin, viewsets.ViewSet):
    default_grid_level = 0.5

    def get_renderers(self):
        # CSV is one row per Bin, only the detail view has the Bins
        renderers = super().get_renderers()
        if self.action == "list":
            renderers = [renderer for renderer in renderers if not isinstance(renderer, BinsCSVRenderer)]
        return renderers

    def get_options(self, filter_species=True):
        options = super().get_options(filter_species)
        try:
            grid_level = float(
                self.request.query_params.get("grid_level", self.default_grid_level)
            )
        except ValueError:
            grid_level = self.default_grid_level

        if grid_level <= 0:
            grid_level = self.default_grid_level

        return dict(options, grid_level=grid_level)

    def fetch_grid_squares(self, options):
        # aggregate all Bins matching the query params into grid squares in
        # Opensearch, see GRID_MAP_SCRIPT in ifcb_datasets/opensearch.py
        params = dict(self.get_script_params(options), gridLevel=options["grid_level"])

        query = {
            "size": 0,
            "track_total_hits": False,
            "query": {"bool": self.get_bool_query()},
            "aggs": {
                "grid": {
                    "scripted_metric": {
                        "init_script": GRID_INIT_SCRIPT,
                        "map_script": GRID_MAP_SCRIPT,
                        "combine_script": GRID_COMBINE_SCRIPT,
                        "reduce_script": GRID_REDUCE_SCRIPT,
                        "params": params,
                    }
                }
            },
        }
        response = connect_opensearch().search(
            body=query, index=SUMMARY_INDEX_NAME, request_timeout=60
        )

        # square keys are the grid point as "{lng index}|{lat index}"
        grid_squares = {}
        for key, square in (response["aggregations"]["grid"]["value"] or {}).items():
            lng_index, lat_index = (int(value) for value in key.split("|"))
            grid_point = (
                lng_index * options["grid_level"],
                lat_index * options["grid_level"],
            )
            grid_squares[grid_point] = square
        return grid_squares

    def get_grid_point(self, bin_data, grid_level):
        lng, lat = bin_data["point"]
        return snap_to_grid(lng, grid_level), snap_to_grid(lat, grid_level)

    def list(self, request):
        cache_key = create_cache_key(request)
        cached_data = cache.get(cache_key)
        if cached_data:
            print("CACHE HIT")
            return Response(cached_data)

        options = self.get_options()
        try:
            grid_squares = self.fetch_grid_squares(options)
        except Exception as err:
            return self.error_response(err)

        # build the GeoJSON response
        geo_field = GeometryField()
        features = []
        for (grid_lng, grid_lat), square in sorted(grid_squares.items()):
            max_mean_values = []
            for species in options["species_ids"]:
                result = square["species"].get(species)
                # no Bins for the species, only with "annotated=true"
                if result is None:
                    continue
                max_mean_values.append(
                    {
                        "species": species,
                        "data": [
                            {
                                "metric_id": "cell_concentration",
                                "metric_name": options["metric_name"],
                                "max_value": result["max"],
                                # Bins without the species count as 0
                                "mean_value": result["sum"] / result["bins"],
                                "units": options["metric_units"],
                                # model agreement for the Bin with the max value
                                "models_agreed": result["modelsAgreed"],
                                "models_run": result["modelsRun"],
                            }
                        ],
                    }
                )

            feature = OrderedDict()
            # required type attribute
            # must be "Feature" according to GeoJSON spec
            feature["type"] = "Feature"
            # set id to be unique geohash
            feature["id"] = encode_geohash(grid_lat, grid_lng, 5)
            feature["geometry"] = geo_field.to_representation(
                Point(grid_lng, grid_lat, srid=4326)
            )
            properties = OrderedDict()
            properties["max_mean_values"] = max_mean_values
            # summary of model agreement for all Bins in the grid square.
            # single_model_bin_count is the number of Bins only one model ran on,
            # where a species counts without any other model agreeing
            properties["model_agreement"] = {
                "agreement": options["agreement"],
                "bin_count": square["bins"],
                "single_model_bin_count": square["singleModelBins"],
                "min_models_run": square["minModelsRun"],
                "max_models_run": square["maxModelsRun"],
            }
            feature["properties"] = properties
            features.append(feature)

        geojson = OrderedDict()
        # must be "FeatureCollection" according to GeoJSON spec
        geojson["type"] = "FeatureCollection"
        geojson["metadata"] = OrderedDict(
            score_thresholds=self.format_score_thresholds(options)
        )
        # required features attribute
        # MUST be present in output according to GeoJSON spec
        geojson["features"] = features

        cache.set(cache_key, geojson, self.cache_timeout)
        return Response(geojson)

    def retrieve(self, request, pk=None):
        # use the unique Geohash from the list view for the pk lookup
        cache_key = create_cache_key(request, pk)
        cached_data = cache.get(cache_key)
        if cached_data:
            print("CACHE HIT")
            return Response(cached_data)

        options = self.get_options()
        grid_level = options["grid_level"]
        not_found = Response(
            {
                "statusCode": 404,
                "body": f"Grid square not found: {pk}",
            },
            status=status.HTTP_404_NOT_FOUND,
        )

        # find the grid square center point from the Geohash. The Geohash cell is
        # smaller than the grid square, so it contains only one grid point
        center = decode_geohash_center(pk)
        if not center:
            return not_found

        grid_lng = snap_to_grid(center[1], grid_level)
        grid_lat = snap_to_grid(center[0], grid_level)
        if encode_geohash(grid_lat, grid_lng, 5) != pk:
            return not_found

        # get the Bins inside the grid square, pad the edges so Bins on the
        # border are included, then match them exactly by snapping to the grid
        padding = grid_level / 2 + 0.000001
        bbox_filter = {
            "geo_bounding_box": {
                "point": {
                    # keep the box inside valid coordinates
                    "bottom_left": [
                        max(grid_lng - padding, -180),
                        max(grid_lat - padding, -90),
                    ],
                    "top_right": [
                        min(grid_lng + padding, 180),
                        min(grid_lat + padding, 90),
                    ],
                }
            }
        }
        try:
            bins = self.fetch_bins(options, extra_filters=[bbox_filter])
        except Exception as err:
            return self.error_response(err)

        bins = sorted(
            (
                bin_data
                for bin_data in bins
                if self.get_grid_point(bin_data, grid_level) == (grid_lng, grid_lat)
            ),
            key=lambda bin_data: (bin_data["sampleTime"], bin_data["binPid"]),
        )
        if not bins:
            return not_found

        if self.is_csv():
            # the grid square's Bins in the ifcb-bins list format, oldest first
            datasets = self.get_datasets()
            geojson = OrderedDict()
            geojson["type"] = "FeatureCollection"
            geojson["metadata"] = OrderedDict(
                grid_square=pk,
                agreement=options["agreement"],
                score_thresholds=self.format_score_thresholds(options),
            )
            geojson["features"] = [
                self.build_feature(bin_data, options, datasets) for bin_data in bins
            ]
            cache.set(cache_key, geojson, self.cache_timeout)
            return Response(geojson)

        timeseries_data = [
            {
                "species": species,
                "species_display": options["species_display"][species],
                "data": [],
            }
            for species in options["species_ids"]
        ]

        for bin_data in bins:
            sample_time = datetime.datetime.fromisoformat(bin_data["sampleTime"])
            date_str = sample_time.astimezone(datetime.UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            # the Bins in a grid square can come from one fixed deployment or be
            # spread across the square by a moving platform, so clients get the
            # location of each Bin to tell those apart
            bin_lng, bin_lat = bin_data["point"]
            for species_item in timeseries_data:
                result = bin_data["species"].get(species_item["species"])
                # with "annotated=true", Bins not annotated as the species
                if result is None:
                    continue
                point = {
                        "sample_time": date_str,
                        "bin_pid": bin_data["binPid"],
                        "latitude": bin_lat,
                        "longitude": bin_lng,
                        "metrics": [
                            {
                                "metric_id": "cell_concentration",
                                "metric_name": options["metric_name"],
                                # 0 if the species wasn't found by enough models
                                "value": result["value"],
                                "units": options["metric_units"],
                            }
                        ],
                        # number of models that found the species, the number that
                        # ran on the Bin, and the number required to agree
                        "models_agreed": result["modelsAgreed"],
                        "models_run": bin_data["modelsRun"],
                        "models_required": bin_data["modelsRequired"],
                    }
                if "modelCounts" in result:
                    point.update(self.format_model_counts(result))
                species_item["data"].append(point)

        # build the GeoJSON response
        geojson = OrderedDict()
        # required type attribute
        # must be "Feature" according to GeoJSON spec
        geojson["type"] = "Feature"
        # set id to be unique geohash
        geojson["id"] = pk
        geo_field = GeometryField()
        geojson["geometry"] = geo_field.to_representation(
            Point(grid_lng, grid_lat, srid=4326)
        )
        geojson["properties"] = OrderedDict(
            score_thresholds=self.format_score_thresholds(options),
            timeseries_data=timeseries_data,
        )

        cache.set(cache_key, geojson, self.cache_timeout)
        return Response(geojson)


# IFCB Dashboard used by the ingest Lambda, for image links of Datasets that aren't
# in the HABhub database
DEFAULT_DASHBOARD_URL = "https://habon-ifcb.whoi.edu"


# API view to return IFCB Bin metadata and species results from AWS Opensearch, like
# the v1 "ifcb-bins" endpoint, with the model agreement options from
# ModelAgreementMixin. The detail view also returns the images that count for each
# species, and "get_species_images" returns links to a species' images.
# The list view takes a "bookmark" param (MapBookmark id) to return the Bins
# matching the bookmark's date range, seasonal, species, agreement and map view
# bounding box filters.
# Other query params override the bookmark's. Pass "page" and/or "page_size" to
# paginate the list, lists for a bookmark are always paginated.
@BINS_SCHEMA
class IfcbBinViewSet(BookmarkFiltersMixin, BinFeaturesMixin, AnnotatedBinsMixin, ModelAgreementMixin, viewsets.ViewSet):
    # Bin pids are the lookup value
    lookup_value_regex = "[^/]+"
    # the list view returns every Bin, so default to a shorter range than the
    # other views if the start_date param isn't set
    default_date_range = relativedelta(months=1)
    # default max number of images returned by get_species_images. The "limit"
    # param changes it, "all" returns every image
    images_limit = 50
    def is_paginated(self):
        return self.bookmark is not None or any(
            param in self.request.query_params for param in self.page_params
        )

    def list_cache_key(self):
        # the full list is cached once for all its pages, using the query params
        # after the bookmark is applied
        params_hash = hashlib.md5(
            json.dumps(self.get_filters(), sort_keys=True).encode()
        ).hexdigest()
        return f"{self.request.path}:{params_hash}:0"

    def fetch_bin(self, options, bin_pid):
        # get one Bin by pid with the images that count for each species,
        # regardless of the date range params
        bins = self.fetch_bins(
            options,
            bool_query={"must": [{"term": {"binPid": bin_pid}}]},
            include_images=True,
        )
        return bins[0] if bins else None

    def get_images(self, bin_data):
        # image pids that count for each species, ordered by the number of models
        # that found them, then their highest score, so the most certain come first
        return {
            species: [
                f"{bin_data['binPid']}_{item[0]:05}"
                # [imageNumber, votes, maxBucket, cells]
                for item in sorted(
                    result["images"], key=lambda item: (-item[1], -item[2], item[0])
                )
            ]
            for species, result in bin_data["species"].items()
        }

    def not_found(self, bin_pid):
        return Response(
            {"statusCode": 404, "body": f"Bin not found: {bin_pid}"},
            status=status.HTTP_404_NOT_FOUND,
        )

    def list(self, request):
        # all Bins matching the query params, newest first like v1
        cache_key = self.list_cache_key()
        geojson = cache.get(cache_key)
        if geojson:
            print("CACHE HIT")
        else:
            options = self.get_options()
            try:
                bins = self.fetch_bins(options)
            except Exception as err:
                return self.error_response(err)

            datasets = self.get_datasets()
            bins.sort(key=lambda bin_data: (bin_data["sampleTime"], bin_data["binPid"]), reverse=True)

            geojson = OrderedDict()
            # must be "FeatureCollection" according to GeoJSON spec
            geojson["type"] = "FeatureCollection"
            geojson["metadata"] = OrderedDict(
                agreement=options["agreement"],
                score_thresholds=self.format_score_thresholds(options),
            )
            geojson["features"] = [
                self.build_feature(bin_data, options, datasets) for bin_data in bins
            ]
            cache.set(cache_key, geojson, self.cache_timeout)

        # CSV has every Bin, the pagination links would be lost
        if not self.is_paginated() or self.is_csv():
            return Response(geojson)

        paginator = BinsPagination()
        features = paginator.paginate_queryset(geojson["features"], request, view=self)
        page = OrderedDict(type=geojson["type"], metadata=OrderedDict(geojson["metadata"]))
        if self.bookmark:
            # the filters the bookmark set, after any query params overrides
            page["metadata"]["bookmark"] = self.bookmark.id
            page["metadata"]["filters"] = self.get_filters()
        page["count"] = paginator.page.paginator.count
        page["next"] = paginator.get_next_link()
        page["previous"] = paginator.get_previous_link()
        page["features"] = features
        return Response(page)

    def retrieve(self, request, pk=None):
        # one Bin by pid, with the images for each species
        self.get_annotation_statuses()
        cache_key = create_cache_key(request, pk)
        cached_data = cache.get(cache_key)
        if cached_data:
            print("CACHE HIT")
            return Response(cached_data)

        options = self.get_options()
        try:
            bin_data = self.fetch_bin(options, pk)
            if not bin_data:
                return self.not_found(pk)
            images = self.get_images(bin_data)
        except Exception as err:
            return self.error_response(err)

        feature = self.build_feature(bin_data, options, self.get_datasets(), images)
        feature["properties"]["agreement"] = options["agreement"]
        feature["properties"]["score_thresholds"] = self.format_score_thresholds(options)
        # number of EcoTaxa annotations of the Bin's images, for each species and in
        # total (including categories that aren't a TargetSpecies). None if the
        # annotations couldn't be fetched
        annotations = self.try_fetch_annotations(pk)
        for species_data in feature["properties"]["cell_concentration_data"]:
            species_data["annotations"] = (
                None if annotations is None
                else self.count_annotations(annotations, species_data["species"])
            )
        feature["properties"]["annotations"] = (
            None if annotations is None else self.count_annotations(annotations)
        )

        cache.set(cache_key, feature, self.cache_timeout)
        return Response(feature)

    def get_images_limit(self):
        # the get_species_images "limit" param, None for all the images
        limit = self.request.query_params.get("limit")
        if limit is None:
            return self.images_limit
        if limit == "all":
            return None
        if not limit.isdigit() or int(limit) < 1:
            raise ValidationError({"limit": 'Must be a positive number or "all"'})
        return int(limit)

    @action(detail=True, methods=["get"])
    def get_species_images(self, request, pk=None):
        # links to the images of one species in the Bin, same format as v1.
        # The species param can be the species ID or display name.
        species_name = request.query_params.get("species", None)
        species = TargetSpecies.objects.filter(
            Q(species_id=species_name) | Q(display_name=species_name)
        ).first()
        if not species_name or not species:
            return Response(
                {"statusCode": 400, "body": f"Unknown species: {species_name}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        self.get_annotation_statuses()
        limit = self.get_images_limit()
        cache_key = create_cache_key(request, pk)
        cached_data = cache.get(cache_key)
        if cached_data:
            print("CACHE HIT")
            return Response(cached_data)

        # the species param can be a display name, so it's handled above
        options = self.get_options(filter_species=False)
        options = dict(
            options,
            species_ids=[species.species_id],
            score_thresholds={
                species.species_id: options["score_thresholds"].get(
                    species.species_id, float(species.autoclass_threshold)
                )
            },
        )
        try:
            bin_data = self.fetch_bin(options, pk)
            if not bin_data:
                return self.not_found(pk)
            images = self.get_images(bin_data)[species.species_id]
        except Exception as err:
            return self.error_response(err)

        dataset = self.get_datasets().get(bin_data["datasetId"])
        dashboard_url = DEFAULT_DASHBOARD_URL
        if dataset:
            dashboard_url = dataset.dashboard_public_url or dataset.dashboard_base_url
        result = bin_data["species"][species.species_id]

        bin_images = {
            "bin": {
                "pid": bin_data["binPid"],
                "dataset_id": bin_data["datasetId"],
                "dataset_link": dashboard_url,
            },
            "species": species.display_name,
            "images": [
                f"{dashboard_url}/{bin_data['datasetId']}/{image_pid}.png"
                for image_pid in images[:limit]
            ],
            # EcoTaxa annotations of the returned images, in the same order. Images
            # without an annotation are left out, None if they couldn't be fetched
            "annotations": self.try_fetch_annotations(
                bin_data["binPid"], image_pids=images[:limit]
            ),
            # number of images that count, the same as image_count in the detail view
            "image_total": len(images),
            # cells in those images, an image with a "_TAG_<n>cell" label counts as n
            "cell_total": result["cellCount"],
            "agreement": options["agreement"],
            "models_agreed": result["modelsAgreed"],
            "models_run": bin_data["modelsRun"],
            "models_required": bin_data["modelsRequired"],
        }

        if bin_images["annotations"]:
            order = {image_pid: index for index, image_pid in enumerate(images)}
            bin_images["annotations"].sort(key=lambda annotation: order.get(annotation["image_pid"], 0))

        cache.set(cache_key, bin_images, self.cache_timeout)
        return Response(bin_images)

    @action(detail=True, methods=["get"])
    def get_annotations(self, request, pk=None):
        # every EcoTaxa annotation of the Bin's images, with links to the images.
        # Optional "species" (TargetSpecies ID) and "annotation_status" filters
        species = request.query_params.get("species") or None
        if species and not TargetSpecies.objects.filter(species_id=species).exists():
            return Response(
                {"statusCode": 400, "body": f"Unknown species: {species}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        self.get_annotation_statuses()

        cache_key = create_cache_key(request, pk)
        cached_data = cache.get(cache_key)
        if cached_data:
            print("CACHE HIT")
            return Response(cached_data)

        try:
            annotations = self.fetch_annotations(pk, species=species)
        except ValidationError:
            raise
        except Exception as err:
            return self.error_response(err)

        # the HABhub dataset of the Bin, None if the Bin isn't in HABhub
        dataset_id = annotations[0]["dataset_id"] if annotations else None
        dashboard_url = DEFAULT_DASHBOARD_URL
        dataset = self.get_datasets().get(dataset_id)
        if dataset:
            dashboard_url = dataset.dashboard_public_url or dataset.dashboard_base_url
        for annotation in annotations:
            annotation["image"] = (
                f"{dashboard_url}/{dataset_id}/{annotation['image_pid']}.png" if dataset_id else None
            )

        data = {
            "bin": {"pid": pk, "dataset_id": dataset_id, "dataset_link": dashboard_url},
            "statuses": self.get_annotation_statuses(),
            "counts": self.count_annotations(annotations),
            "annotations": annotations,
        }
        cache.set(cache_key, data, self.cache_timeout)
        return Response(data)


# Lightweight API view for showing where Bins were sampled on a map. Returns one GeoJSON
# Point for each location with Bins matching the date, dataset and bounding box params,
# with the number of Bins and their date range. Bins are grouped in Opensearch by a
# geotile grid fine enough (~7 cm) that only Bins at the same location are combined, so
# fixed stations are one point and ship tracks a point for each Bin.
@BIN_LOCATIONS_SCHEMA
class IfcbBinLocationsViewSet(AnnotatedBinsMixin, ModelAgreementMixin, viewsets.ViewSet):
    # geotile_grid precision, 29 is the max (~7 cm tiles)
    tile_precision = 29
    # number of locations to return per page of the composite aggregation
    locations_page_size = 10000
    # only return the aggregation fields needed to keep the response small
    filter_path = ",".join(
        f"aggregations.locations.{field}"
        for field in (
            "after_key",
            "buckets.key",
            "buckets.doc_count",
            "buckets.point.location",
            "buckets.start.value_as_string",
            "buckets.end.value_as_string",
            "buckets.datasets.buckets.key",
        )
    )

    def fetch_locations(self):
        composite = {
            "size": self.locations_page_size,
            "sources": [
                {
                    "tile": {
                        "geotile_grid": {
                            "field": "point",
                            "precision": self.tile_precision,
                        }
                    }
                }
            ],
        }
        query = {
            "size": 0,
            "track_total_hits": False,
            "query": {"bool": self.get_bool_query()},
            "aggs": {
                "locations": {
                    "composite": composite,
                    "aggs": {
                        "point": {"geo_centroid": {"field": "point"}},
                        "start": {"min": {"field": "sampleTime"}},
                        "end": {"max": {"field": "sampleTime"}},
                        "datasets": {"terms": {"field": "datasetId", "size": 10}},
                    },
                }
            },
        }

        os_client = connect_opensearch()
        locations = []
        # page through all locations using the composite "after_key"
        while True:
            response = os_client.search(
                body=query,
                index=SUMMARY_INDEX_NAME,
                request_timeout=60,
                filter_path=self.filter_path,
            )
            results = response.get("aggregations", {}).get("locations", {})
            buckets = results.get("buckets", [])
            locations.extend(buckets)

            if len(buckets) < self.locations_page_size or not results.get("after_key"):
                return locations
            composite["after"] = results["after_key"]

    def list(self, request):
        cache_key = create_cache_key(request)
        cached_data = cache.get(cache_key)
        if cached_data:
            print("CACHE HIT")
            return Response(cached_data)

        try:
            locations = self.fetch_locations()
        except Exception as err:
            return self.error_response(err)

        features = []
        for location in locations:
            point = location["point"]["location"]
            features.append(
                {
                    "type": "Feature",
                    "id": location["key"]["tile"],
                    "geometry": {
                        "type": "Point",
                        "coordinates": [round(point["lon"], 6), round(point["lat"], 6)],
                    },
                    "properties": {
                        "bin_count": location["doc_count"],
                        "dataset_ids": [
                            dataset["key"]
                            for dataset in location.get("datasets", {}).get("buckets", [])
                        ],
                        "start_time": location["start"]["value_as_string"],
                        "end_time": location["end"]["value_as_string"],
                    },
                }
            )

        geojson = OrderedDict()
        # must be "FeatureCollection" according to GeoJSON spec
        geojson["type"] = "FeatureCollection"
        geojson["metadata"] = OrderedDict(
            location_count=len(features),
            bin_count=sum(location["doc_count"] for location in locations),
        )
        geojson["features"] = features

        cache.set(cache_key, geojson, self.cache_timeout)
        return Response(geojson)
