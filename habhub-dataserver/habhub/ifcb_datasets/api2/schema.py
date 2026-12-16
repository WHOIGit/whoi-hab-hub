"""
OpenAPI (Swagger) documentation for the v2 API views, used by drf-spectacular.
The v2 views don't use serializers, so the query params and responses are
described here. See /api/docs/ for the generated docs.
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)

QUERY = OpenApiParameter.QUERY
PATH = OpenApiParameter.PATH


# filters shared by the v2 views, see ScoresFiltersMixin
def date_params(default_range="1 year"):
    return [
        OpenApiParameter(
            "start_date", OpenApiTypes.DATE, QUERY,
            description=f"Start of the date range (yyyy-mm-dd). Default: {default_range} before today.",
        ),
        OpenApiParameter(
            "end_date", OpenApiTypes.DATE, QUERY,
            description="End of the date range (yyyy-mm-dd), the whole day is included. Default: today.",
        ),
        OpenApiParameter(
            "seasonal", OpenApiTypes.BOOL, QUERY,
            description=(
                "Only return the same part of each year in the date range, from the "
                "start_date month/day to the end_date month/day. Ex: start_date=2020-06-01, "
                "end_date=2026-07-31 returns June-July of 2020 to 2026."
            ),
        ),
        OpenApiParameter(
            "exclude_month_range", OpenApiTypes.BOOL, QUERY,
            description="With seasonal=true, return the rest of each year instead of the start-end months.",
        ),
    ]


SPECIES = OpenApiParameter(
    "species", OpenApiTypes.STR, QUERY,
    description=(
        "Comma separated TargetSpecies IDs (see /api/v1/core/target-species/), "
        "ex: Alexandrium_catenella,Pseudo-nitzschia. Default: all TargetSpecies. "
        "Unknown species return a 400 error."
    ),
)
DATASET_ID = OpenApiParameter(
    "dataset_id", OpenApiTypes.STR, QUERY,
    description="Comma separated IFCB Dashboard dataset IDs, ex: harpswell,mvco.",
)
MODEL_ID = OpenApiParameter(
    "model_id", OpenApiTypes.STR, QUERY,
    description="Comma separated classifier model IDs to use. Default: all models.",
)
SCORE_GTE = OpenApiParameter(
    "score_gte", OpenApiTypes.FLOAT, QUERY,
    description=(
        "Minimum classifier score for an image to count, for all species. Default: each "
        "species' TargetSpecies autoclass_threshold. Values below 0.5 are raised to 0.5."
    ),
)
BBOX = [
    OpenApiParameter(
        "bbox_sw", OpenApiTypes.STR, QUERY,
        description=(
            "South-west corner of a bounding box as longitude,latitude, ex: -71,41. Use "
            "with bbox_ne. Longitudes past 180 are wrapped, and boxes can cross the 180 "
            "degree meridian (west > east)."
        ),
    ),
    OpenApiParameter(
        "bbox_ne", OpenApiTypes.STR, QUERY,
        description="North-east corner of the bounding box as longitude,latitude, ex: -69,43.",
    ),
]
AGREEMENT = OpenApiParameter(
    "agreement", OpenApiTypes.STR, QUERY,
    enum=["any", "majority", "strict"], default="majority",
    description=(
        "How many of the classifier models that ran on a Bin must find an image for it "
        "to count: any = at least 1, majority = at least half, strict = at least 80%. "
        "A Bin with one model counts for all three. The cell concentration is the number "
        "of images that count / mL analyzed."
    ),
)
BOOKMARK = OpenApiParameter(
    "bookmark", OpenApiTypes.INT, QUERY,
    description=(
        "MapBookmark ID (see /api/v1/core/map-bookmarks/). Applies the bookmark's date "
        "range, seasonal, species, agreement and map view bounding box filters. Other "
        "query params override the bookmark's. Unknown bookmarks return a 404 error."
    ),
)


def page_params(default_size, max_size):
    return [
        OpenApiParameter("page", OpenApiTypes.INT, QUERY, description="Page number, from the next/previous links."),
        OpenApiParameter(
            "page_size", OpenApiTypes.INT, QUERY,
            description=f"Results per page, up to {max_size}. Default: {default_size}.",
        ),
    ]


ERROR_RESPONSES = {
    400: OpenApiResponse(OpenApiTypes.OBJECT, description="Invalid query params."),
    502: OpenApiResponse(OpenApiTypes.OBJECT, description="The Opensearch query failed."),
}


def json_response(description, example=None, name="Example"):
    return OpenApiResponse(
        OpenApiTypes.OBJECT,
        description=description,
        examples=[OpenApiExample(name, value=example)] if example else None,
    )


ANNOTATION_STATUS = OpenApiParameter(
    "annotation_status", OpenApiTypes.STR, QUERY,
    description=(
        "EcoTaxa annotation status: validated, dubious or both comma separated. "
        "Default: validated,dubious."
    ),
)
ANNOTATED = OpenApiParameter(
    "annotated", OpenApiTypes.BOOL, QUERY,
    description=(
        "true to only use Bins with EcoTaxa annotations of the requested species, "
        "filtered by annotation_status. Each Bin only has results for the species "
        "it's annotated as, other species are left out. Annotations of other taxa "
        "don't count. Default: false."
    ),
)
ANNOTATED_FILTERS = [ANNOTATED, ANNOTATION_STATUS]
ANNOTATED_IMAGES = OpenApiParameter(
    "annotated", OpenApiTypes.BOOL, QUERY,
    description=(
        "true to only return the records of images with an EcoTaxa annotation of "
        "the record's species, filtered by annotation_status. Tagged labels like "
        "Karenia_TAG_2cell count as their species. Default: false."
    ),
)

SPECIES_SCORES_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ifcb_species_scores_list",
        summary="Image classifier scores",
        description=(
            "The classifier result for every image, one record per image per model, from "
            "Opensearch. Pages are sorted by sample time, image and model. Follow the "
            "links.next URL to get the next page; the search_after/search_before cursors "
            "in the links aren't meant to be built by hand."
        ),
        parameters=[
            BOOKMARK,
            *date_params(),
            SPECIES,
            DATASET_ID,
            MODEL_ID,
            OpenApiParameter(
                "score_gte", OpenApiTypes.FLOAT, QUERY,
                description="Only return records with a score of at least this value.",
            ),
            *BBOX,
            ANNOTATED_IMAGES,
            ANNOTATION_STATUS,
            *page_params(1000, 10000),
            OpenApiParameter(
                "search_after", OpenApiTypes.STR, QUERY,
                description="Cursor for the next page, from links.next.",
            ),
            OpenApiParameter(
                "search_before", OpenApiTypes.STR, QUERY,
                description="Cursor for the previous page, from links.previous.",
            ),
        ],
        responses={
            200: json_response(
                "A page of image score records. bookmark and filters are only included "
                "for bookmark requests.",
                {
                    "links": {
                        "next": "https://habhub-api.whoi.edu/api/v2/ifcb-species-scores/?search_after=1781309443000%2CD20260613T001043_IFCB125_00018%2CHABLAB_20240110_NMS&page=2",
                        "previous": None,
                    },
                    "totalHits": 2998992,
                    "page": 1,
                    "pageSize": 1000,
                    "results": [
                        {
                            "Index": "species-scores",
                            "Id": "D20260613T001043_IFCB125_00002_HABLAB_20240110_NMS",
                            "Source": {
                                "binPid": "D20260613T001043_IFCB125",
                                "imagePid": "D20260613T001043_IFCB125_00002",
                                "imageNumber": 2,
                                "datasetId": "harpswell",
                                "sampleTime": "2026-06-13T00:10:43+00:00",
                                "point": [-69.957882, 43.792114],
                                "mlAnalyzed": 3.565,
                                "modelId": "HABLAB_20240110_NMS",
                                "species": "detritus",
                                "score": 0.773,
                            },
                            "sort": [1781309443000, "D20260613T001043_IFCB125_00002", "HABLAB_20240110_NMS"],
                        }
                    ],
                },
            ),
            **ERROR_RESPONSES,
            404: OpenApiResponse(OpenApiTypes.OBJECT, description="Bookmark not found."),
        },
    )
)


# Hidden from the API docs: its counts include every model's records with no
# score threshold or model agreement, so they don't match the other v2 endpoints.
FIXED_METRICS_SCHEMA = extend_schema(exclude=True)


MODEL_COUNTS = OpenApiParameter(
    "model_counts", OpenApiTypes.BOOL, QUERY,
    description=(
        "true to add modelCounts (each model's images and cells of the species above "
        "the threshold, by model ID) and agreementCounts (the images and cells with "
        "enough votes for any, majority and strict agreement) to each species. "
        "Default: false."
    ),
)
FORMAT = OpenApiParameter(
    "format", OpenApiTypes.STR, QUERY, enum=["json", "csv"],
    description=(
        "csv returns one row per Bin with columns like \"<species> cell_concentration\", "
        "and with model_counts=true \"<species> <modelId> image_count\" and "
        "\"<species> majority image_count\". CSV responses aren't paginated. Default: json."
    ),
)

GRID_FILTERS = [
    *date_params(),
    SPECIES,
    AGREEMENT,
    SCORE_GTE,
    MODEL_ID,
    DATASET_ID,
    *BBOX,
    OpenApiParameter(
        "annotated", OpenApiTypes.BOOL, QUERY,
        description=(
            "true to only use Bins with EcoTaxa annotations of the requested species, "
            "filtered by annotation_status. Each Bin only counts for the species it's "
            "annotated as: a species is left out of a grid square (and a Bin out of a "
            "species' timeseries) without annotations of it, and the mean is over the "
            "Bins annotated as the species. Annotations of other taxa don't count. "
            "Default: false."
        ),
    ),
    ANNOTATION_STATUS,
]
GRID_LEVEL = OpenApiParameter(
    "grid_level", OpenApiTypes.FLOAT, QUERY, default=0.5,
    description="Grid square size in degrees, ex: 0.5 or 1.",
)

SPATIAL_GRID_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ifcb_spatial_grid_list",
        summary="Species cell concentrations on a map grid",
        description=(
            "Bins grouped into grid squares, with the max and mean cell concentration of "
            "each species. Same format as /api/v1/ifcb-spatial-grid/, with the model "
            "agreement options. Square IDs are geohashes, use them with the detail "
            "endpoint."
        ),
        parameters=[*GRID_FILTERS, GRID_LEVEL],
        responses={
            200: json_response(
                "GeoJSON FeatureCollection, one Feature per grid square.",
                {
                    "type": "FeatureCollection",
                    "metadata": {"scoreThresholds": [{"species": "Karenia", "scoreThreshold": 0.5}]},
                    "features": [
                        {
                            "type": "Feature",
                            "id": "dry4r",
                            "geometry": {"type": "Point", "coordinates": [-70.0, 44.0]},
                            "properties": {
                                "maxMeanValues": [
                                    {
                                        "species": "Karenia",
                                        "data": [
                                            {
                                                "metricId": "cell_concentration",
                                                "metricName": "Cell Concentration",
                                                "maxValue": 463,
                                                "meanValue": 28.64,
                                                "units": "cells/L",
                                                "modelsAgreed": 2,
                                                "modelsRun": 3,
                                            }
                                        ],
                                    }
                                ],
                                "modelAgreement": {
                                    "agreement": "majority",
                                    "binCount": 119,
                                    "singleModelBinCount": 0,
                                    "minModelsRun": 3,
                                    "maxModelsRun": 3,
                                },
                            },
                        }
                    ],
                },
            ),
            **ERROR_RESPONSES,
        },
    ),
    retrieve=extend_schema(
        operation_id="v2_ifcb_spatial_grid_retrieve",
        summary="Time series for one grid square",
        description=(
            "Every Bin in one grid square with each species' cell concentration, like the "
            "v1 per-square time series. Use the same query params as the grid request. "
            "format=csv returns the square's Bins, oldest first, in the same CSV format "
            "as the ifcb-bins list."
        ),
        parameters=[
            OpenApiParameter("id", OpenApiTypes.STR, PATH, description="Grid square geohash from the grid list, ex: dry4r."),
            *GRID_FILTERS,
            GRID_LEVEL,
            MODEL_COUNTS,
            FORMAT,
        ],
        responses={
            200: json_response(
                "GeoJSON Feature with the square's timeseriesData for each species, or CSV "
                "with format=csv. With model_counts=true each timeseries point has "
                "modelCounts and agreementCounts."
            ),
            **ERROR_RESPONSES,
            404: OpenApiResponse(OpenApiTypes.OBJECT, description="Invalid geohash or no Bins in the square."),
        },
    ),
)


BIN_FEATURE_EXAMPLE = {
    "id": "D20261201T163001_IFCB125",
    "type": "Feature",
    "geometry": {"type": "Point", "coordinates": [-69.957882, 43.792114]},
    "properties": {
        "pid": "D20261201T163001_IFCB125",
        "dataset": 3,
        "datasetId": "harpswell",
        "sampleTime": "2026-12-01T16:30:01Z",
        "mlAnalyzed": 4.17,
        "modelIds": ["HABLAB_20240110_NMS", "HABLAB_20240110_Tripos1"],
        "modelsRun": 2,
        "modelsRequired": 2,
        "speciesFound": ["Karenia"],
        "cellConcentrationData": [
            {"species": "Karenia", "cellConcentration": 719, "imageCount": 3, "cellCount": 3, "modelsAgreed": 2}
        ],
    },
}

ANNOTATION_EXAMPLE = {
    "imagePid": "D20241120T164038_IFCB193_05063",
    "datasetId": "azmp",
    "status": "validated",
    "species": "Karenia",
    "taxonId": 31576,
    "taxonName": "Karenia mikimotoi<Karenia",
    "taxonLineage": ["Karenia mikimotoi", "Karenia", "Kareniaceae"],
    "annotatedAt": "2026-02-12T00:00:00",
    "ecotaxaProjectId": 20740,
    "ecotaxaObjectId": 2074000150009,
}


BINS_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ifcb_bins_list",
        summary="IFCB Bins with species results",
        description=(
            "Every Bin matching the filters, newest first, with each species' cell "
            "concentration. Returns all Bins unless page or page_size is set. Requests "
            "with a bookmark are paginated, except format=csv which returns every Bin."
        ),
        parameters=[BOOKMARK, *date_params("1 month"), SPECIES, AGREEMENT, SCORE_GTE, MODEL_ID, DATASET_ID, *BBOX, *ANNOTATED_FILTERS, MODEL_COUNTS, FORMAT, *page_params(100, 1000)],
        responses={
            200: json_response(
                "GeoJSON FeatureCollection, one Feature per Bin. Paginated responses add "
                "count, next and previous, and bookmark requests add metadata.bookmark and "
                "metadata.filters.",
                {
                    "type": "FeatureCollection",
                    "metadata": {
                        "agreement": "majority",
                        "scoreThresholds": [{"species": "Karenia", "scoreThreshold": 0.5}],
                    },
                    "count": 38804,
                    "next": "https://habhub-api.whoi.edu/api/v2/ifcb-bins/?bookmark=1&page=2",
                    "previous": None,
                    "features": [BIN_FEATURE_EXAMPLE],
                },
            ),
            **ERROR_RESPONSES,
            404: OpenApiResponse(OpenApiTypes.OBJECT, description="Bookmark or page not found."),
        },
    ),
    retrieve=extend_schema(
        operation_id="v2_ifcb_bins_retrieve",
        summary="One IFCB Bin",
        description=(
            "One Bin with each species' results and the image IDs that count, most "
            "certain first. Date filters don't apply. properties.annotations and each "
            "species' annotations count the Bin's EcoTaxa annotations by status."
        ),
        parameters=[
            OpenApiParameter("id", OpenApiTypes.STR, PATH, description="Bin pid, ex: D20261201T163001_IFCB125."),
            SPECIES, AGREEMENT, SCORE_GTE, MODEL_ID, ANNOTATION_STATUS, MODEL_COUNTS, FORMAT,
        ],
        responses={
            200: json_response(
                "GeoJSON Feature. Each species in cellConcentrationData also has "
                "imageNumbers, and properties has agreement and scoreThresholds.",
            ),
            404: OpenApiResponse(OpenApiTypes.OBJECT, description="Bin not found."),
            502: ERROR_RESPONSES[502],
        },
    ),
    get_species_images=extend_schema(
        operation_id="v2_ifcb_bins_species_images",
        summary="Image links for one species in a Bin",
        description=(
            "Links to the images of one species that count in the Bin, same format as v1. "
            "annotations has the EcoTaxa annotations of the returned images."
        ),
        parameters=[
            OpenApiParameter("id", OpenApiTypes.STR, PATH, description="Bin pid."),
            OpenApiParameter(
                "species", OpenApiTypes.STR, QUERY, required=True,
                description="TargetSpecies ID or display name.",
            ),
            OpenApiParameter(
                "limit", OpenApiTypes.STR, QUERY,
                description=(
                    "Max number of images to return, a positive number or \"all\". "
                    "The most certain images come first. Default: 50."
                ),
            ),
            AGREEMENT, SCORE_GTE, MODEL_ID, ANNOTATION_STATUS,
        ],
        responses={
            200: json_response("The Bin and its image links."),
            400: OpenApiResponse(OpenApiTypes.OBJECT, description="Unknown species or invalid limit."),
            404: OpenApiResponse(OpenApiTypes.OBJECT, description="Bin not found."),
        },
    ),
    get_annotations=extend_schema(
        operation_id="v2_ifcb_bins_annotations",
        summary="EcoTaxa annotations of a Bin's images",
        description=(
            "Every human annotation of the Bin's images from the synced EcoTaxa projects, "
            "ordered by image number, with a link to each image. species is the HABhub "
            "TargetSpecies the EcoTaxa category counts as, null for other categories."
        ),
        parameters=[
            OpenApiParameter("id", OpenApiTypes.STR, PATH, description="Bin pid."),
            OpenApiParameter(
                "species", OpenApiTypes.STR, QUERY,
                description="Only annotations of this TargetSpecies ID.",
            ),
            ANNOTATION_STATUS,
        ],
        responses={
            200: json_response(
                "The Bin, the number of annotations by status and the annotations.",
                {
                    "bin": {
                        "pid": "D20241120T164038_IFCB193",
                        "datasetId": "azmp",
                        "datasetLink": "https://habon-ifcb.whoi.edu",
                    },
                    "statuses": ["validated", "dubious"],
                    "counts": {"validated": 1, "dubious": 0},
                    "annotations": [
                        dict(
                            ANNOTATION_EXAMPLE,
                            image="https://habon-ifcb.whoi.edu/azmp/D20241120T164038_IFCB193_05063.png",
                        )
                    ],
                },
            ),
            400: OpenApiResponse(OpenApiTypes.OBJECT, description="Unknown species or annotation_status."),
            502: ERROR_RESPONSES[502],
        },
    ),
)


BIN_LOCATIONS_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ifcb_bin_locations_list",
        summary="IFCB sampling locations",
        description=(
            "Lightweight GeoJSON points for every location with Bins in the date range, "
            "for showing all sampling locations on a map. Doesn't calculate any species "
            "results."
        ),
        parameters=[*date_params(), DATASET_ID, *BBOX, *ANNOTATED_FILTERS],
        responses={
            200: json_response(
                "GeoJSON FeatureCollection, one Feature per location.",
                {
                    "type": "FeatureCollection",
                    "metadata": {"locationCount": 2, "binCount": 232},
                    "features": [
                        {
                            "type": "Feature",
                            "id": "29/164106700/195647077",
                            "geometry": {"type": "Point", "coordinates": [-69.957882, 43.792114]},
                            "properties": {
                                "binCount": 119,
                                "datasetIds": ["harpswell"],
                                "startTime": "2026-11-01T00:01:32.000Z",
                                "endTime": "2026-11-02T23:55:25.000Z",
                            },
                        }
                    ],
                },
            ),
            **ERROR_RESPONSES,
        },
    )
)
