import pytest
from rest_framework.test import APIClient

from habhub.core.models import MapBookmark

pytestmark = pytest.mark.django_db

URL = "/api/v1/core/map-bookmarks/"

BOOKMARK = {
    "startDate": "2026-06-01T00:00:00Z",
    "endDate": "2026-06-30T00:00:00Z",
    "species": ["Pseudo-nitzschia"],
    "dataLayers": ["cell_concentration_spatialgrid_layer"],
    "latitude": "42.89",
    "longitude": "-69.75",
    "zoom": "6.7",
}


def create(**fields):
    return APIClient().post(URL, dict(BOOKMARK, **fields), format="json")


class TestMapBookmarkAgreement:
    def test_defaults_to_majority(self):
        response = create()
        assert response.status_code == 201
        assert response.json()["agreement"] == "majority"

    @pytest.mark.parametrize("agreement", ["any", "majority", "strict"])
    def test_saves_agreement(self, agreement):
        response = create(agreement=agreement)
        assert response.status_code == 201
        bookmark = MapBookmark.objects.get(pk=response.json()["id"])
        assert bookmark.agreement == agreement
        assert APIClient().get(f"{URL}{bookmark.pk}/").json()["agreement"] == agreement

    def test_invalid_agreement(self):
        response = create(agreement="all")
        assert response.status_code == 400
        assert "agreement" in response.json()


class TestMapBookmarkDates:
    def test_fixed_dates_are_strings(self):
        # the browsable API form needs strings, raw datetimes broke it
        pk = create().json()["id"]
        data = APIClient().get(f"{URL}{pk}/").json()
        assert data["startDate"] == "2026-06-01T00:00:00Z"
        assert data["endDate"] == "2026-06-30T00:00:00Z"
        assert APIClient().get(f"{URL}{pk}/", HTTP_ACCEPT="text/html").status_code == 200

    def test_relative_date_range(self):
        pk = create(relativeDateRange=30).json()["id"]
        data = APIClient().get(f"{URL}{pk}/").json()
        assert data["startDate"] != "2026-06-01T00:00:00Z"
        assert isinstance(data["startDate"], str) and data["startDate"].endswith("Z")


class TestMapBookmarkBoundingBox:
    def test_saves_bounding_box(self):
        response = create(bboxSw=[-70.5, 43.5], bboxNe=[-69.5, 44.5])
        assert response.status_code == 201
        data = APIClient().get(f"{URL}{response.json()['id']}/").json()
        assert data["bboxSw"] == [-70.5, 43.5]
        assert data["bboxNe"] == [-69.5, 44.5]

    def test_bounding_box_is_optional(self):
        data = create().json()
        assert data["bboxSw"] is None
        assert data["bboxNe"] is None

    @pytest.mark.parametrize(
        "fields",
        [
            # both corners are needed
            {"bboxSw": [-70.5, 43.5]},
            # [longitude, latitude]
            {"bboxSw": [-70.5], "bboxNe": [-69.5, 44.5]},
            {"bboxSw": [-70.5, 95], "bboxNe": [-69.5, 96]},
            # south of the north-east corner
            {"bboxSw": [-70.5, 44.5], "bboxNe": [-69.5, 43.5]},
        ],
    )
    def test_invalid_bounding_box(self, fields):
        assert create(**fields).status_code == 400
