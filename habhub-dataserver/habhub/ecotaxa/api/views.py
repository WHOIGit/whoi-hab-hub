# API views for the EcoTaxa data layer, from the HABhub database copy of the EcoTaxa
# projects (habhub/ecotaxa/sync.py). Separate from the IFCB classifier views:
#   ecotaxa-objects: every field of each object, GeoJSON or CSV
#   ecotaxa-spatial-grid: object counts by EcoTaxa category in map grid squares
#   ecotaxa-taxa: the categories with object counts, for map legends and filters
#   ecotaxa-projects: the synced EcoTaxa projects
# All take the EcotaxaFiltersMixin filters. Responses are cached for an hour, an
# EcoTaxa sync clears the cache.
from collections import OrderedDict

from django.contrib.gis.db.models import Collect
from django.contrib.gis.db.models.functions import Centroid, SnapToGrid
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.db.models import Count, Max, Min
from rest_framework import status, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from habhub.ifcb_datasets.api.cache_utils import create_cache_key
from habhub.ifcb_datasets.api2.paginators import BinsPagination
from habhub.ifcb_datasets.api2.views import decode_geohash_center, encode_geohash, snap_to_grid
from ..models import EcotaxaObject, EcotaxaProject, EcotaxaTaxon
from .filters import EcotaxaFiltersMixin
from .renderers import EcotaxaRenderers, RowsCSVRenderer
from .schema import OBJECTS_SCHEMA, PROJECTS_SCHEMA, SPATIAL_GRID_SCHEMA, TAXA_SCHEMA

CACHE_TIMEOUT = 60 * 60


def isoformat(value):
    return value.isoformat().replace("+00:00", "Z") if value else None


def coordinates(point):
    return [round(point.x, 6), round(point.y, 6)] if point else None


def format_taxon(taxon):
    if taxon is None:
        return None
    return OrderedDict(
        taxon_id=taxon.taxon_id,
        name=taxon.name,
        display_name=taxon.display_name or taxon.name,
        lineage=taxon.lineage,
        aphia_id=taxon.aphia_id,
        rank=taxon.rank,
    )


def format_image(image):
    return OrderedDict(
        rank=image.rank,
        url=image.url,
        thumb_url=image.thumb_url,
        width=image.width,
        height=image.height,
        thumb_width=image.thumb_width,
        thumb_height=image.thumb_height,
        file_name=image.file_name,
        orig_file_name=image.orig_file_name,
        image_id=image.image_id,
    )


class CachedMixin:
    renderer_classes = EcotaxaRenderers

    def is_csv(self):
        renderer = getattr(self.request, "accepted_renderer", None)
        return getattr(renderer, "format", None) == RowsCSVRenderer.format

    def cached(self, build, pk=0):
        # the response data for the request, built once an hour
        cache_key = create_cache_key(self.request, pk)
        data = cache.get(cache_key)
        if data is None:
            data = build()
            if isinstance(data, Response):
                return data
            cache.set(cache_key, data, CACHE_TIMEOUT)
        return Response(data)


@OBJECTS_SCHEMA
class EcotaxaObjectViewSet(EcotaxaFiltersMixin, CachedMixin, viewsets.ViewSet):
    # max rows of a CSV download, use filters for more
    max_csv_rows = 200000

    def get_objects(self):
        return (
            self.filter_objects()
            .select_related("taxon", "target_species", "project", "sample", "acquisition")
            .prefetch_related("images")
            .order_by("-sample_time", "object_id")
        )

    def build_properties(self, obj, detail=False):
        properties = OrderedDict(
            object_id=obj.object_id,
            orig_id=obj.orig_id,
            sample_time=isoformat(obj.sample_time),
            status=obj.status,
            taxon=format_taxon(obj.taxon),
            species=obj.target_species.species_id if obj.target_species else None,
            classif_who=obj.classif_who,
            classif_who_name=obj.classif_who_name,
            classif_when=isoformat(obj.classif_when),
            classif_score=obj.classif_score,
            classif_auto_id=obj.classif_auto_id,
            classif_auto_score=obj.classif_auto_score,
            classif_auto_when=isoformat(obj.classif_auto_when),
            classif_crossvalidation_id=obj.classif_crossvalidation_id,
            # EcoTaxa's location, the geometry falls back to the IFCB Bin's
            latitude=obj.latitude,
            longitude=obj.longitude,
            objdate=obj.objdate.isoformat() if obj.objdate else None,
            objtime=obj.objtime.isoformat() if obj.objtime else None,
            depth_min=obj.depth_min,
            depth_max=obj.depth_max,
            sunpos=obj.sunpos,
            complement_info=obj.complement_info,
            object_link=obj.object_link,
            image_count=obj.image_count,
            images=[format_image(image) for image in obj.images.all()],
            free_columns=obj.free_columns,
            bin_pid=obj.bin_pid or None,
            image_number=obj.image_number,
            dataset_id=obj.dataset_id or None,
            project=OrderedDict(project_id=obj.project.project_id, title=obj.project.title),
            sample=OrderedDict(
                sample_id=obj.sample.sample_id, orig_id=obj.sample.orig_id
            ) if obj.sample else None,
            acquisition=OrderedDict(
                acquisition_id=obj.acquisition.acquisition_id, orig_id=obj.acquisition.orig_id
            ) if obj.acquisition else None,
        )
        if detail:
            properties["project"].update(
                url=obj.project.url,
                instrument=obj.project.instrument,
                free_column_names=obj.project.free_columns,
            )
            if obj.sample:
                properties["sample"].update(
                    latitude=obj.sample.latitude,
                    longitude=obj.sample.longitude,
                    dataportal_descriptor=obj.sample.dataportal_descriptor,
                    free_columns=obj.sample.free_columns,
                )
            if obj.acquisition:
                properties["acquisition"].update(
                    instrument=obj.acquisition.instrument,
                    free_columns=obj.acquisition.free_columns,
                    process_free_columns=obj.acquisition.process_free_columns,
                )
        return properties

    def build_feature(self, obj, detail=False):
        return OrderedDict(
            type="Feature",
            id=obj.object_id,
            geometry={"type": "Point", "coordinates": coordinates(obj.point)} if obj.point else None,
            properties=self.build_properties(obj, detail),
        )

    def build_row(self, obj):
        # one CSV line, EcoTaxa's "fre." free column names and "sam."/"acq." prefixes
        # for the sample and acquisition free columns
        taxon = obj.taxon
        image = next(iter(obj.images.all()), None)
        row = OrderedDict(
            object_id=obj.object_id,
            orig_id=obj.orig_id,
            sample_time=isoformat(obj.sample_time),
            longitude=round(obj.point.x, 6) if obj.point else None,
            latitude=round(obj.point.y, 6) if obj.point else None,
            status=obj.status,
            taxon_id=taxon.taxon_id if taxon else None,
            taxon_name=(taxon.display_name or taxon.name) if taxon else None,
            taxon_lineage=">".join(reversed(taxon.lineage)) if taxon else None,
            aphia_id=taxon.aphia_id if taxon else None,
            species=obj.target_species.species_id if obj.target_species else None,
            classif_who=obj.classif_who,
            classif_who_name=obj.classif_who_name,
            classif_when=isoformat(obj.classif_when),
            classif_score=obj.classif_score,
            classif_auto_id=obj.classif_auto_id,
            classif_auto_score=obj.classif_auto_score,
            classif_auto_when=isoformat(obj.classif_auto_when),
            classif_crossvalidation_id=obj.classif_crossvalidation_id,
            ecotaxa_latitude=obj.latitude,
            ecotaxa_longitude=obj.longitude,
            objdate=obj.objdate.isoformat() if obj.objdate else None,
            objtime=obj.objtime.isoformat() if obj.objtime else None,
            depth_min=obj.depth_min,
            depth_max=obj.depth_max,
            sunpos=obj.sunpos,
            complement_info=obj.complement_info,
            object_link=obj.object_link,
            image_count=obj.image_count,
            image_url=image.url if image else None,
            image_width=image.width if image else None,
            image_height=image.height if image else None,
            bin_pid=obj.bin_pid,
            image_number=obj.image_number,
            dataset_id=obj.dataset_id,
            project_id=obj.project.project_id,
            sample_id=obj.sample_id,
            sample_orig_id=obj.sample.orig_id if obj.sample else None,
            acquisition_id=obj.acquisition_id,
            acquisition_orig_id=obj.acquisition.orig_id if obj.acquisition else None,
        )
        for name, value in obj.free_columns.items():
            row[f"fre.{name}"] = value
        if obj.sample:
            for name, value in obj.sample.free_columns.items():
                row[f"sam.{name}"] = value
        if obj.acquisition:
            for name, value in obj.acquisition.free_columns.items():
                row[f"acq.{name}"] = value
            for name, value in obj.acquisition.process_free_columns.items():
                row[f"prc.{name}"] = value
        return row

    def list(self, request):
        if self.is_csv():
            def build():
                objects = self.get_objects()
                if objects.count() > self.max_csv_rows:
                    raise ValidationError(
                        {"format": f"More than {self.max_csv_rows} objects, use filters to download fewer"}
                    )
                return {"rows": [self.build_row(obj) for obj in objects.iterator(chunk_size=2000)]}

            return self.cached(build)

        def build():
            paginator = BinsPagination()
            page = paginator.paginate_queryset(self.get_objects(), request, view=self)
            return OrderedDict(
                type="FeatureCollection",
                count=paginator.page.paginator.count,
                next=paginator.get_next_link(),
                previous=paginator.get_previous_link(),
                features=[self.build_feature(obj) for obj in page],
            )

        return self.cached(build)

    def retrieve(self, request, pk=None):
        def build():
            try:
                obj = self.get_objects().get(object_id=int(pk))
            except (ValueError, EcotaxaObject.DoesNotExist):
                return Response(
                    {"statusCode": 404, "body": f"Object not found: {pk}"}, status=status.HTTP_404_NOT_FOUND
                )
            if self.is_csv():
                return {"rows": [self.build_row(obj)]}
            return self.build_feature(obj, detail=True)

        return self.cached(build, pk)


class TaxaCountsMixin:
    def taxa_info(self, taxon_ids):
        return {
            taxon.taxon_id: taxon
            for taxon in EcotaxaTaxon.objects.filter(taxon_id__in=[taxon_id for taxon_id in taxon_ids if taxon_id])
        }

    def taxon_count(self, taxon_id, species, count, taxa):
        taxon = taxa.get(taxon_id)
        return OrderedDict(
            taxon_id=taxon_id,
            name=(taxon.display_name or taxon.name) if taxon else None,
            species=species,
            count=count,
        )


# Map grid of the objects' counts by EcoTaxa category, like the ifcb-spatial-grid
# endpoint. Squares are snapped with PostGIS ST_SnapToGrid, and have the same Geohash
# IDs as the IFCB grid. Objects without a location aren't included.
@SPATIAL_GRID_SCHEMA
class EcotaxaSpatialGridViewSet(EcotaxaFiltersMixin, TaxaCountsMixin, CachedMixin, viewsets.ViewSet):
    default_grid_level = 0.5

    def get_renderers(self):
        # CSV is one row per sample, only the detail view has the samples
        renderers = super().get_renderers()
        if self.action == "list":
            renderers = [renderer for renderer in renderers if not isinstance(renderer, RowsCSVRenderer)]
        return renderers

    def get_grid_level(self):
        try:
            grid_level = float(self.request.query_params.get("grid_level", self.default_grid_level))
        except ValueError:
            raise ValidationError({"grid_level": "Must be a number of degrees"})
        if grid_level <= 0:
            raise ValidationError({"grid_level": "Must be more than 0"})
        return grid_level

    def gridded(self, grid_level):
        return self.filter_objects().exclude(point=None).annotate(grid=SnapToGrid("point", grid_level))

    def list(self, request):
        grid_level = self.get_grid_level()

        def build():
            objects = self.gridded(grid_level).order_by()
            squares = {}
            for row in objects.values("grid").annotate(
                object_count=Count("object_id"),
                sample_count=Count("sample", distinct=True),
                start_time=Min("sample_time"),
                end_time=Max("sample_time"),
            ):
                squares[(row["grid"].x, row["grid"].y)] = dict(row, taxa=[])
            counts = list(
                objects.values("grid", "taxon__taxon_id", "target_species__species_id").annotate(count=Count("object_id"))
            )
            taxa = self.taxa_info({row["taxon__taxon_id"] for row in counts})
            totals = {}
            for row in counts:
                key = (row["taxon__taxon_id"], row["target_species__species_id"])
                squares[(row["grid"].x, row["grid"].y)]["taxa"].append(
                    self.taxon_count(*key, row["count"], taxa)
                )
                totals[key] = totals.get(key, 0) + row["count"]

            features = []
            for (lng, lat), square in sorted(squares.items()):
                square["taxa"].sort(key=lambda item: (-item["count"], item["name"] or ""))
                features.append(
                    OrderedDict(
                        type="Feature",
                        id=encode_geohash(lat, lng, 5),
                        geometry={"type": "Point", "coordinates": [lng, lat]},
                        properties=OrderedDict(
                            object_count=square["object_count"],
                            sample_count=square["sample_count"],
                            start_time=isoformat(square["start_time"]),
                            end_time=isoformat(square["end_time"]),
                            taxa=square["taxa"],
                        ),
                    )
                )
            metadata = OrderedDict(
                grid_level=grid_level,
                object_count=sum(totals.values()),
                taxa=sorted(
                    (self.taxon_count(*key, count, taxa) for key, count in totals.items()),
                    key=lambda item: (-item["count"], item["name"] or ""),
                ),
            )
            return OrderedDict(type="FeatureCollection", metadata=metadata, features=features)

        return self.cached(build)

    def retrieve(self, request, pk=None):
        grid_level = self.get_grid_level()

        def build():
            not_found = Response(
                {"statusCode": 404, "body": f"Grid square not found: {pk}"}, status=status.HTTP_404_NOT_FOUND
            )
            center = decode_geohash_center(pk)
            if not center:
                return not_found
            grid_lng = snap_to_grid(center[1], grid_level)
            grid_lat = snap_to_grid(center[0], grid_level)
            if encode_geohash(grid_lat, grid_lng, 5) != pk:
                return not_found

            # counts by sample and category, the samples are IFCB Bins in IFCB projects
            rows = list(
                self.gridded(grid_level)
                .filter(grid__equals=Point(grid_lng, grid_lat, srid=4326))
                .order_by()
                .values(
                    "sample_id", "sample__orig_id", "bin_pid", "dataset_id",
                    "taxon__taxon_id", "target_species__species_id",
                )
                .annotate(count=Count("object_id"), sample_time=Min("sample_time"), center=Centroid(Collect("point")))
            )
            if not rows:
                return not_found
            taxa = self.taxa_info({row["taxon__taxon_id"] for row in rows})

            samples = {}
            for row in rows:
                sample = samples.setdefault(
                    row["sample_id"],
                    OrderedDict(
                        sample_time=row["sample_time"],
                        sample_id=row["sample_id"],
                        sample=row["sample__orig_id"],
                        bin_pid=row["bin_pid"] or None,
                        dataset_id=row["dataset_id"] or None,
                        longitude=round(row["center"].x, 6),
                        latitude=round(row["center"].y, 6),
                        counts={},
                    ),
                )
                # each category's row has the sample's earliest time of its objects
                times = [time for time in (sample["sample_time"], row["sample_time"]) if time]
                sample["sample_time"] = min(times) if times else None
                key = (row["taxon__taxon_id"], row["target_species__species_id"])
                sample["counts"][key] = sample["counts"].get(key, 0) + row["count"]
            samples = sorted(
                samples.values(), key=lambda sample: (sample["sample_time"] is None, sample["sample_time"], sample["sample_id"] or 0)
            )
            keys = sorted(
                {key for sample in samples for key in sample["counts"]},
                key=lambda key: (-sum(sample["counts"].get(key, 0) for sample in samples), (taxa.get(key[0]).display_name if taxa.get(key[0]) else "")),
            )

            if self.is_csv():
                csv_rows = []
                for sample in samples:
                    row = OrderedDict(
                        sample_time=isoformat(sample["sample_time"]),
                        sample=sample["sample"],
                        bin_pid=sample["bin_pid"],
                        dataset_id=sample["dataset_id"],
                        latitude=sample["latitude"],
                        longitude=sample["longitude"],
                        object_count=sum(sample["counts"].values()),
                    )
                    for key in keys:
                        name = self.taxon_count(*key, 0, taxa)["name"] or f"taxon {key[0]}"
                        row[f"{name} count"] = sample["counts"].get(key, 0)
                    csv_rows.append(row)
                return {"rows": csv_rows}

            timeseries_data = []
            for key in keys:
                item = self.taxon_count(*key, sum(sample["counts"].get(key, 0) for sample in samples), taxa)
                item["data"] = [
                    OrderedDict(
                        sample_time=isoformat(sample["sample_time"]),
                        sample_id=sample["sample_id"],
                        sample=sample["sample"],
                        bin_pid=sample["bin_pid"],
                        dataset_id=sample["dataset_id"],
                        latitude=sample["latitude"],
                        longitude=sample["longitude"],
                        count=sample["counts"][key],
                    )
                    for sample in samples
                    if key in sample["counts"]
                ]
                timeseries_data.append(item)
            return OrderedDict(
                type="Feature",
                id=pk,
                geometry={"type": "Point", "coordinates": [grid_lng, grid_lat]},
                properties=OrderedDict(
                    grid_level=grid_level,
                    object_count=sum(item["count"] for item in timeseries_data),
                    sample_count=len(samples),
                    timeseries_data=timeseries_data,
                ),
            )

        return self.cached(build, pk)


# The EcoTaxa categories of the objects matching the filters, with their counts
@TAXA_SCHEMA
class EcotaxaTaxonViewSet(EcotaxaFiltersMixin, CachedMixin, viewsets.ViewSet):
    def list(self, request):
        def build():
            counts = list(
                self.filter_objects()
                .order_by()
                .values("taxon__taxon_id", "target_species__species_id")
                .annotate(count=Count("object_id"))
            )
            taxa = {
                taxon.taxon_id: taxon
                for taxon in EcotaxaTaxon.objects.filter(taxon_id__in=[row["taxon__taxon_id"] for row in counts])
            }
            results = []
            for row in counts:
                item = format_taxon(taxa.get(row["taxon__taxon_id"])) or OrderedDict(taxon_id=row["taxon__taxon_id"])
                item["species"] = row["target_species__species_id"]
                item["object_count"] = row["count"]
                results.append(item)
            results.sort(key=lambda item: (-item["object_count"], item.get("display_name") or ""))
            return OrderedDict(count=len(results), results=results)

        return self.cached(build)


@PROJECTS_SCHEMA
class EcotaxaProjectViewSet(CachedMixin, viewsets.ViewSet):
    def build_project(self, project):
        dates = project.ecotaxa_objects.aggregate(start=Min("sample_time"), end=Max("sample_time"))
        return OrderedDict(
            project_id=project.project_id,
            title=project.title,
            url=project.url,
            instrument=project.instrument,
            active=project.active,
            last_synced=isoformat(project.last_synced),
            object_count=project.object_count,
            start_time=isoformat(dates["start"]),
            end_time=isoformat(dates["end"]),
            free_column_names=project.free_columns,
        )

    def list(self, request):
        return self.cached(
            lambda: OrderedDict(results=[self.build_project(project) for project in EcotaxaProject.objects.all()])
        )

    def retrieve(self, request, pk=None):
        def build():
            project = EcotaxaProject.objects.filter(project_id=pk).first() if str(pk).isdigit() else None
            if project is None:
                return Response(
                    {"statusCode": 404, "body": f"Project not found: {pk}"}, status=status.HTTP_404_NOT_FOUND
                )
            return self.build_project(project)

        return self.cached(build, pk)
