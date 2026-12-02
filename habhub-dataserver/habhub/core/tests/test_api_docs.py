import pytest
from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.validation import validate_schema
from rest_framework.test import APIClient

pytestmark = pytest.mark.django_db


@pytest.fixture
def schema():
    GENERATOR_STATS.reset()
    schema = SchemaGenerator().get_schema(request=None, public=True)
    yield schema
    GENERATOR_STATS.reset()


def test_schema_is_valid_openapi(schema):
    validate_schema(schema)
    # errors mean a view was left out of the docs
    assert not GENERATOR_STATS._error_cache


def test_every_endpoint_is_documented(schema):
    paths = schema["paths"]
    for path in (
        "/api/v1/core/map-bookmarks/",
        "/api/v1/core/data-density/",
        "/api/v2/ifcb-species-scores/",
        "/api/v2/ifcb-spatial-grid/",
        "/api/v2/ifcb-spatial-grid/{id}/",
        "/api/v2/ifcb-bins/",
        "/api/v2/ifcb-bins/{id}/",
        "/api/v2/ifcb-bins/{id}/get_species_images/",
        "/api/v2/ifcb-bin-locations/",
    ):
        assert path in paths, path


def test_replaced_v1_endpoints_are_hidden(schema):
    paths = schema["paths"]
    for prefix in (
        "/api/v1/ifcb-datasets/",
        "/api/v1/ifcb-spatial-grid/",
        "/api/v1/ifcb-bins/",
        "/api/v2/ifcb-fixed-metrics/",
    ):
        assert not [path for path in paths if path.startswith(prefix)], prefix


def test_v2_params_and_tags(schema):
    operation = schema["paths"]["/api/v2/ifcb-bins/"]["get"]
    assert operation["operationId"] == "v2_ifcb_bins_list"
    assert operation["tags"] == ["v2 ifcb-bins"]
    params = {param["name"]: param for param in operation["parameters"]}
    assert {"bookmark", "start_date", "species", "agreement", "bbox_sw", "page_size"} <= params.keys()
    assert params["agreement"]["schema"]["enum"] == ["any", "majority", "strict"]
    # v1 and v2 endpoints with the same name have their own operation IDs
    operation_ids = [
        operation["operationId"] for path in schema["paths"].values() for operation in path.values()
    ]
    assert len(operation_ids) == len(set(operation_ids))


@pytest.mark.parametrize("url", ["/api/schema/", "/api/docs/", "/api/redoc/"])
def test_docs_pages(url):
    assert APIClient().get(url).status_code == 200
