import csv
import io

import pytest
from django.core.cache import cache

from habhub.ifcb_datasets.api.cache_utils import clear_v2_annotation_cache

pytestmark = pytest.mark.django_db

OBJECTS_URL = "/api/v2/ecotaxa-objects/"
GRID_URL = "/api/v2/ecotaxa-spatial-grid/"


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()


@pytest.fixture
def objects(make_object, taxa):
    # grid square dry4r (-70, 44): 2 samples, 2 categories. Another square at
    # (-66.5, 43.5), and an object without a location
    return [
        make_object(1, taxa["mikimotoi"], -70.1, 43.9, "2024-08-10T12:00:00"),
        make_object(2, taxa["cryptophyta"], -70.1, 43.9, "2024-08-10T12:00:00"),
        make_object(3, taxa["cryptophyta"], -70.1, 43.9, "2024-08-10T12:00:00"),
        make_object(4, taxa["mikimotoi"], -69.9, 44.1, "2024-08-11T12:00:00", status="dubious"),
        make_object(5, taxa["cryptophyta"], -66.6, 43.6, "2023-05-01T00:00:00", status="predicted", dataset_id="azmp"),
        make_object(6, taxa["karenia"], None, None, "2022-01-01T00:00:00", dataset_id=""),
    ]


def ids(response):
    return [feature["id"] for feature in response.json()["features"]]


def csv_rows(response):
    assert response["Content-Type"].startswith("text/csv")
    return list(csv.DictReader(io.StringIO(response.content.decode())))


class TestObjects:
    def test_list(self, api_client, objects):
        response = api_client.get(OBJECTS_URL)

        assert response.status_code == 200
        data = response.json()
        assert data["type"] == "FeatureCollection"
        assert data["count"] == 6
        # newest first
        assert ids(response) == [4, 1, 2, 3, 5, 6]
        feature = data["features"][1]
        assert feature["geometry"] == {"type": "Point", "coordinates": [-70.1, 43.9]}
        properties = feature["properties"]
        assert properties["orig_id" if "orig_id" in properties else "origId"].endswith("_00001")
        assert properties["sampleTime"] == "2024-08-10T12:00:00Z"
        assert properties["taxon"] == {
            "taxonId": 31576,
            "name": "Karenia mikimotoi",
            "displayName": "Karenia mikimotoi<Karenia",
            "lineage": ["Karenia mikimotoi", "Karenia", "Biota"],
            "aphiaId": 233024,
            "rank": "Species",
        }
        assert properties["species"] == "Karenia"
        assert properties["images"][0]["url"] == "https://ecotaxa.obs-vlfr.fr/vault/1347/1.png"
        # the EcoTaxa column names aren't camelCased
        assert properties["freeColumns"] == {"roi_number": 1}
        assert properties["project"] == {"projectId": 20740, "title": "AZMP_subset"}
        # no location
        assert data["features"][-1]["geometry"] is None

    def test_pages(self, api_client, objects):
        data = api_client.get(OBJECTS_URL, {"page_size": 2, "page": 2}).json()
        assert [feature["id"] for feature in data["features"]] == [2, 3]
        assert data["count"] == 6
        assert "page=3" in data["next"]

    @pytest.mark.parametrize(
        "params, expected",
        [
            ({"start_date": "2024-08-11"}, [4]),
            ({"end_date": "2023-12-31"}, [5, 6]),
            ({"start_date": "2022-06-01", "end_date": "2024-09-01", "seasonal": "true"}, [4, 1, 2, 3]),
            ({"bbox_sw": "-71,43", "bbox_ne": "-70,44"}, [1, 2, 3]),
            ({"bbox_sw": "-66.8,43", "bbox_ne": "-66.4,44"}, [5]),
            # crosses the 180 degree meridian: 175 to 180 and -180 to -69.95
            ({"bbox_sw": "175,43", "bbox_ne": "-69.95,44"}, [1, 2, 3]),
            ({"status": "predicted,dubious"}, [4, 5]),
            ({"species": "Karenia"}, [4, 1, 6]),
            # with the child categories
            ({"taxon_id": "18761"}, [4, 1, 6]),
            ({"taxon_id": "376"}, [2, 3, 5]),
            ({"dataset_id": "azmp"}, [5]),
            ({"project_id": "20740"}, [4, 1, 2, 3, 5, 6]),
            ({"project_id": "1"}, []),
        ],
    )
    def test_filters(self, api_client, objects, params, expected):
        response = api_client.get(OBJECTS_URL, params)
        assert response.status_code == 200
        assert ids(response) == expected

    def test_bin_pid_filter(self, api_client, objects):
        response = api_client.get(OBJECTS_URL, {"bin_pid": objects[3].bin_pid})
        assert ids(response) == [4]

    @pytest.mark.parametrize(
        "params",
        [
            {"species": "Unknown"},
            {"status": "nope"},
            {"taxon_id": "abc"},
            {"start_date": "2024-13-01"},
            {"bbox_sw": "-70", "bbox_ne": "-69,44"},
        ],
    )
    def test_invalid_filters(self, api_client, objects, params):
        assert api_client.get(OBJECTS_URL, params).status_code == 400

    def test_csv(self, api_client, objects):
        response = api_client.get(OBJECTS_URL, {"format": "csv", "species": "Karenia"})

        rows = csv_rows(response)
        # every matching object, not a page
        assert [row["object_id"] for row in rows] == ["4", "1", "6"]
        row = rows[1]
        assert row["taxon_name"] == "Karenia mikimotoi<Karenia"
        assert row["taxon_lineage"] == "Biota>Karenia>Karenia mikimotoi"
        assert row["species"] == "Karenia"
        assert row["latitude"] == "43.9"
        assert row["image_url"] == "https://ecotaxa.obs-vlfr.fr/vault/1347/1.png"
        # EcoTaxa style free column names
        assert row["fre.roi_number"] == "1"
        assert row["sam.source"] == "IFCB110"
        assert rows[2]["latitude"] == ""

    def test_csv_too_many(self, api_client, objects, monkeypatch):
        from habhub.ecotaxa.api.views import EcotaxaObjectViewSet

        monkeypatch.setattr(EcotaxaObjectViewSet, "max_csv_rows", 2)
        assert api_client.get(OBJECTS_URL, {"format": "csv"}).status_code == 400

    def test_detail(self, api_client, objects, project):
        response = api_client.get(f"{OBJECTS_URL}1/")

        assert response.status_code == 200
        properties = response.json()["properties"]
        assert properties["objectId"] == 1
        assert properties["sample"]["freeColumns"] == {"source": "IFCB110"}
        assert properties["acquisition"]["processFreeColumns"] == {}
        assert properties["project"]["url"] == "https://ecotaxa.obs-vlfr.fr/prj/20740"
        assert properties["project"]["freeColumnNames"]["object"] == {"roi_number": "n01"}

    def test_detail_not_found(self, api_client, objects):
        assert api_client.get(f"{OBJECTS_URL}999/").status_code == 404
        assert api_client.get(f"{OBJECTS_URL}abc/").status_code == 404

    def test_cached(self, api_client, objects, make_object, taxa):
        assert api_client.get(OBJECTS_URL).json()["count"] == 6
        make_object(7, taxa["karenia"])
        assert api_client.get(OBJECTS_URL).json()["count"] == 6
        cache.clear()
        assert api_client.get(OBJECTS_URL).json()["count"] == 7

    def test_sync_clears_cache(self, monkeypatch):
        # an EcoTaxa sync clears the EcoTaxa endpoints' cache
        patterns = []
        monkeypatch.setattr(cache, "delete_pattern", patterns.append, raising=False)
        clear_v2_annotation_cache()
        for path in ("ecotaxa-objects", "ecotaxa-spatial-grid", "ecotaxa-taxa", "ecotaxa-projects", "ifcb-bins"):
            assert f"*/api/v2/{path}/*" in patterns


class TestSpatialGrid:
    def test_list(self, api_client, objects):
        response = api_client.get(GRID_URL, {"grid_level": "0.5"})

        assert response.status_code == 200
        data = response.json()
        # the object without a location isn't on the grid
        assert data["metadata"]["objectCount"] == 5
        assert data["metadata"]["taxa"] == [
            {"taxonId": 376, "name": "Cryptophyta", "species": None, "count": 3},
            {"taxonId": 31576, "name": "Karenia mikimotoi<Karenia", "species": "Karenia", "count": 2},
        ]
        squares = {feature["id"]: feature for feature in data["features"]}
        assert set(squares) == {"dry4r", "dx8xq"}
        square = squares["dry4r"]
        assert square["geometry"] == {"type": "Point", "coordinates": [-70.0, 44.0]}
        assert square["properties"] == {
            "objectCount": 4,
            "sampleCount": 2,
            "startTime": "2024-08-10T12:00:00Z",
            "endTime": "2024-08-11T12:00:00Z",
            "taxa": [
                {"taxonId": 376, "name": "Cryptophyta", "species": None, "count": 2},
                {"taxonId": 31576, "name": "Karenia mikimotoi<Karenia", "species": "Karenia", "count": 2},
            ],
        }

    def test_list_filters(self, api_client, objects):
        data = api_client.get(GRID_URL, {"species": "Karenia"}).json()
        assert [feature["id"] for feature in data["features"]] == ["dry4r"]
        assert data["features"][0]["properties"]["objectCount"] == 2

    def test_list_no_csv(self, api_client, objects):
        assert api_client.get(GRID_URL, {"format": "csv"}).status_code == 404

    def test_invalid_grid_level(self, api_client, objects):
        assert api_client.get(GRID_URL, {"grid_level": "abc"}).status_code == 400
        assert api_client.get(GRID_URL, {"grid_level": "0"}).status_code == 400

    def test_detail(self, api_client, objects):
        response = api_client.get(f"{GRID_URL}dry4r/", {"grid_level": "0.5"})

        assert response.status_code == 200
        data = response.json()
        assert data["geometry"]["coordinates"] == [-70.0, 44.0]
        assert data["properties"]["objectCount"] == 4
        assert data["properties"]["sampleCount"] == 2
        cryptophyta, karenia = data["properties"]["timeseriesData"]
        assert cryptophyta["name"] == "Cryptophyta"
        assert cryptophyta["count"] == 2
        assert [(point["sampleTime"], point["count"]) for point in cryptophyta["data"]] == [("2024-08-10T12:00:00Z", 2)]
        assert [(point["sampleTime"], point["count"]) for point in karenia["data"]] == [
            ("2024-08-10T12:00:00Z", 1),
            ("2024-08-11T12:00:00Z", 1),
        ]
        point = karenia["data"][1]
        assert (point["latitude"], point["longitude"]) == (44.1, -69.9)
        assert point["binPid"] == objects[3].bin_pid
        assert point["datasetId"] == "harpswell"

    def test_detail_csv(self, api_client, objects):
        rows = csv_rows(api_client.get(f"{GRID_URL}dry4r/", {"format": "csv"}))

        assert [row["sample_time"] for row in rows] == ["2024-08-10T12:00:00Z", "2024-08-11T12:00:00Z"]
        assert rows[0]["object_count"] == "3"
        assert rows[0]["Cryptophyta count"] == "2"
        assert rows[0]["Karenia mikimotoi<Karenia count"] == "1"
        assert rows[1]["Cryptophyta count"] == "0"

    def test_detail_not_found(self, api_client, objects):
        assert api_client.get(f"{GRID_URL}ab!!c/").status_code == 404
        # a square without objects
        assert api_client.get(f"{GRID_URL}drt2z/").status_code == 404


class TestTaxa:
    def test_list(self, api_client, objects):
        data = api_client.get("/api/v2/ecotaxa-taxa/").json()

        assert data["count"] == 3
        assert [(item["taxonId"], item["objectCount"]) for item in data["results"]] == [
            (376, 3), (31576, 2), (18761, 1),
        ]
        assert data["results"][1]["species"] == "Karenia"
        assert data["results"][1]["aphiaId"] == 233024

    def test_filters(self, api_client, objects):
        data = api_client.get("/api/v2/ecotaxa-taxa/", {"status": "validated"}).json()
        assert [(item["taxonId"], item["objectCount"]) for item in data["results"]] == [(376, 2), (18761, 1), (31576, 1)]


class TestProjects:
    def test_list(self, api_client, objects, project):
        data = api_client.get("/api/v2/ecotaxa-projects/").json()

        project_data = data["results"][0]
        assert project_data["projectId"] == 20740
        assert project_data["url"] == "https://ecotaxa.obs-vlfr.fr/prj/20740"
        assert project_data["instrument"] == "IFCB"
        assert project_data["startTime"] == "2022-01-01T00:00:00Z"
        assert project_data["endTime"] == "2024-08-11T12:00:00Z"
        assert project_data["freeColumnNames"]["object"] == {"roi_number": "n01"}

    def test_detail(self, api_client, project):
        assert api_client.get("/api/v2/ecotaxa-projects/20740/").json()["title"] == "AZMP_subset"
        assert api_client.get("/api/v2/ecotaxa-projects/1/").status_code == 404
