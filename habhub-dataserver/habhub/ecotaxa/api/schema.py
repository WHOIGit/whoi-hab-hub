# OpenAPI docs for the EcoTaxa views, see habhub/ecotaxa/api/views.py
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view

from habhub.ifcb_datasets.api2.schema import BBOX, page_params

QUERY = OpenApiParameter.QUERY
PATH = OpenApiParameter.PATH
TAGS = ["EcoTaxa"]

FILTERS = [
    OpenApiParameter(
        "start_date", OpenApiTypes.DATE, QUERY,
        description="Start of the sample date range (yyyy-mm-dd). Default: no limit.",
    ),
    OpenApiParameter(
        "end_date", OpenApiTypes.DATE, QUERY,
        description="End of the sample date range (yyyy-mm-dd), the whole day is included. Default: no limit.",
    ),
    OpenApiParameter(
        "seasonal", OpenApiTypes.BOOL, QUERY,
        description="true to only include the same part of each year, from start_date's to end_date's month and day.",
    ),
    OpenApiParameter(
        "exclude_month_range", OpenApiTypes.BOOL, QUERY,
        description="With seasonal=true, the rest of each year instead.",
    ),
    *BBOX,
    OpenApiParameter("project_id", OpenApiTypes.STR, QUERY, description="EcoTaxa project IDs, comma separated."),
    OpenApiParameter(
        "taxon_id", OpenApiTypes.STR, QUERY,
        description="EcoTaxa category IDs, comma separated. Includes their child categories.",
    ),
    OpenApiParameter(
        "species", OpenApiTypes.STR, QUERY,
        description="TargetSpecies IDs, comma separated: objects in categories mapped to the species.",
    ),
    OpenApiParameter(
        "status", OpenApiTypes.STR, QUERY,
        description="Classification status: predicted, validated and/or dubious, comma separated. Default: all.",
    ),
    OpenApiParameter("dataset_id", OpenApiTypes.STR, QUERY, description="IFCB Dashboard dataset IDs, comma separated."),
    OpenApiParameter("bin_pid", OpenApiTypes.STR, QUERY, description="IFCB Bin pids, comma separated."),
]
FORMAT = OpenApiParameter(
    "format", OpenApiTypes.STR, QUERY, enum=["json", "csv"],
    description="csv returns one row per object (or sample) instead of GeoJSON. Default: json.",
)
GRID_LEVEL = OpenApiParameter(
    "grid_level", OpenApiTypes.FLOAT, QUERY, default=0.5,
    description="Grid square size in degrees, ex: 0.5 or 1.",
)
ERRORS = {400: OpenApiResponse(OpenApiTypes.OBJECT, description="Invalid query params.")}
NOT_FOUND = {404: OpenApiResponse(OpenApiTypes.OBJECT, description="Not found.")}

OBJECTS_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ecotaxa_objects_list",
        tags=TAGS,
        summary="EcoTaxa objects",
        description=(
            "Classified objects (predicted, validated or dubious) of the synced EcoTaxa projects, "
            "newest first, with every EcoTaxa field: classification, location, time, depth, "
            "images and the project's free columns (free_columns, by name). The geometry is "
            "EcoTaxa's location, or the IFCB Bin's when EcoTaxa doesn't have one, null if "
            "neither is known. format=csv returns every matching object (up to 200,000), with "
            "free columns as fre.<name>, sam.<name> and acq.<name> columns."
        ),
        parameters=[*FILTERS, FORMAT, *page_params(100, 1000)],
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="GeoJSON FeatureCollection, or CSV."), **ERRORS},
    ),
    retrieve=extend_schema(
        operation_id="v2_ecotaxa_objects_retrieve",
        tags=TAGS,
        summary="One EcoTaxa object",
        description="An object with its sample, acquisition and process free columns.",
        parameters=[
            OpenApiParameter("id", OpenApiTypes.INT, PATH, description="EcoTaxa object ID (objid)."),
            FORMAT,
        ],
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="GeoJSON Feature."), **NOT_FOUND},
    ),
)

SPATIAL_GRID_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ecotaxa_spatial_grid_list",
        tags=TAGS,
        summary="EcoTaxa object counts on a map grid",
        description=(
            "Objects grouped into grid squares, with the number of objects in each EcoTaxa "
            "category (taxa, most first). Square IDs are Geohashes like the IFCB grid. "
            "metadata.taxa has the totals for the map legend. Objects without a location "
            "aren't included."
        ),
        parameters=[*FILTERS, GRID_LEVEL],
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="GeoJSON FeatureCollection."), **ERRORS},
    ),
    retrieve=extend_schema(
        operation_id="v2_ecotaxa_spatial_grid_retrieve",
        tags=TAGS,
        summary="EcoTaxa counts for one grid square",
        description=(
            "The counts of each category in each sample (an IFCB Bin in IFCB projects) in the "
            "grid square, as timeseriesData for each category. format=csv returns one row per "
            "sample with a \"<category> count\" column for each category. Use the same query "
            "params as the grid request."
        ),
        parameters=[
            OpenApiParameter("id", OpenApiTypes.STR, PATH, description="Grid square Geohash from the grid list."),
            *FILTERS,
            GRID_LEVEL,
            FORMAT,
        ],
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="GeoJSON Feature, or CSV."), **ERRORS, **NOT_FOUND},
    ),
)

TAXA_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ecotaxa_taxa_list",
        tags=TAGS,
        summary="EcoTaxa categories",
        description=(
            "The EcoTaxa categories of the objects matching the filters, with their number "
            "of objects (most first) and the TargetSpecies they count as."
        ),
        parameters=FILTERS,
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="The categories."), **ERRORS},
    ),
)

PROJECTS_SCHEMA = extend_schema_view(
    list=extend_schema(
        operation_id="v2_ecotaxa_projects_list",
        tags=TAGS,
        summary="Synced EcoTaxa projects",
        description="The EcoTaxa projects synced to HABhub, with their free column names and date range.",
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="The projects.")},
    ),
    retrieve=extend_schema(
        operation_id="v2_ecotaxa_projects_retrieve",
        tags=TAGS,
        summary="One synced EcoTaxa project",
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, PATH, description="EcoTaxa project ID.")],
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="The project."), **NOT_FOUND},
    ),
)
