import copy
import csv
import datetime
import io

import pytest
from django.utils import timezone

from habhub.core.models import MapBookmark

from habhub.ifcb_datasets.opensearch import ANNOTATIONS_INDEX_NAME, SCORES_INDEX_NAME, SUMMARY_INDEX_NAME


def script_field_params(search):
    return search["body"]["script_fields"]["binResult"]["script"]["params"]

pytestmark = pytest.mark.django_db

DATE_PARAMS = {"start_date": "2026-08-01", "end_date": "2026-08-31"}


def species_result(value=0, image_count=0, models_agreed=0, images=None, cell_count=None):
    # binResult() result for a species, images are [imageNumber, votes, maxBucket, cells]
    result = {
        "value": value,
        "imageCount": image_count,
        "cellCount": image_count if cell_count is None else cell_count,
        "modelsAgreed": models_agreed,
    }
    if images is not None:
        result["images"] = images
    return result


def bin_hit(pid, sample_time, lat, lng, species, models_run=3, models_required=2, dataset="harpswell"):
    # summary index hit, doc values and the binResult() script field
    return {
        "fields": {
            "binPid": [pid],
            "datasetId": [dataset],
            "mlAnalyzed": [4.170000076293945],
            "modelIds": ["modelA", "modelB", "modelC"][:models_run],
            "point": [f"{lat}, {lng}"],
            "sampleTime": [sample_time],
            "binResult": [
                {
                    "modelsRun": models_run,
                    "modelsRequired": models_required,
                    "species": species,
                }
            ],
        },
        "sort": [pid],
    }


def hits(*items):
    return {"hits": {"hits": list(items)}}


def script_params(search):
    return search["body"]["aggs"]["grid"]["scripted_metric"]["params"]


class TestSpatialGridList:
    url = "/api/v2/ifcb-spatial-grid/"

    def test_annotated(self, api_client, grid_response):
        response = annotated_species_response(
            [("BIN1", "Karenia"), ("BIN1", "Pseudo-nitzschia"), ("BIN2", "Karenia")]
        )
        grid_response.responses[ANNOTATIONS_INDEX_NAME] = response

        result = api_client.get(self.url, dict(DATE_PARAMS, annotated="true", annotation_status="dubious"))

        assert result.status_code == 200
        search = grid_response.searches_for(SUMMARY_INDEX_NAME)[0]
        query = search["body"]["query"]["bool"]
        assert {"terms": {"binPid": ["BIN1", "BIN2"]}} in query["must"]
        # each Bin only counts for the species it's annotated as
        assert script_params(search)["annotatedSpecies"] == {
            "BIN1": ["Karenia", "Pseudo-nitzschia"],
            "BIN2": ["Karenia"],
        }
        filters = response.requests[0]["query"]["bool"]["filter"]
        assert {"terms": {"status": ["dubious"]}} in filters
        # only annotations of the requested species, not other taxa
        assert {"terms": {"species": ["Karenia", "Pseudo-nitzschia"]}} in filters
        # the annotated Bins are looked up once
        assert len(response.requests) == 1

    def test_annotated_species_param(self, api_client, grid_response):
        response = annotated_species_response([("BIN2", "Karenia")])
        grid_response.responses[ANNOTATIONS_INDEX_NAME] = response

        api_client.get(self.url, dict(DATE_PARAMS, annotated="true", species="Karenia"))

        # Bins only annotated as another species are skipped
        assert {"terms": {"species": ["Karenia"]}} in response.requests[0]["query"]["bool"]["filter"]
        search = grid_response.searches_for(SUMMARY_INDEX_NAME)[0]
        assert {"terms": {"binPid": ["BIN2"]}} in search["body"]["query"]["bool"]["must"]
        assert script_params(search)["annotatedSpecies"] == {"BIN2": ["Karenia"]}

    def test_annotated_species_bins(self, api_client, grid_response):
        grid_response.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response([("BIN1", "Karenia")])
        # the square's Bins are only annotated as Karenia
        square = grid_response.responses[SUMMARY_INDEX_NAME]["aggregations"]["grid"]["value"]["-140|88"]
        square["species"]["Karenia"]["bins"] = 2
        del square["species"]["Pseudo-nitzschia"]

        data = api_client.get(self.url, dict(DATE_PARAMS, annotated="true")).json()

        values = data["features"][0]["properties"]["maxMeanValues"]
        assert [item["species"] for item in values] == ["Karenia"]
        # mean over the Bins annotated as the species
        assert values[0]["data"][0]["meanValue"] == 400.0

    def test_not_annotated_no_species_filter(self, api_client, grid_response):
        api_client.get(self.url, DATE_PARAMS)
        assert "annotatedSpecies" not in script_params(grid_response.searches_for(SUMMARY_INDEX_NAME)[0])

    def test_annotated_invalid_status(self, api_client, grid_response):
        result = api_client.get(self.url, dict(DATE_PARAMS, annotated="true", annotation_status="nope"))
        assert result.status_code == 400

    def test_annotated_error(self, api_client, grid_response):
        def fail(body):
            raise RuntimeError("Opensearch error")

        grid_response.responses[ANNOTATIONS_INDEX_NAME] = fail
        assert api_client.get(self.url, dict(DATE_PARAMS, annotated="true")).status_code == 502

    @pytest.fixture
    def grid_response(self, fake_opensearch, target_species):
        # one grid square at (-70, 44), keys are the grid point indexes for 0.5 degrees
        fake_opensearch.responses[SUMMARY_INDEX_NAME] = {
            "aggregations": {
                "grid": {
                    "value": {
                        "-140|88": {
                            "bins": 4,
                            "singleModelBins": 1,
                            "minModelsRun": 1,
                            "maxModelsRun": 3,
                            "species": {
                                "Karenia": {"bins": 4, "max": 500, "sum": 800, "modelsAgreed": 2, "modelsRun": 3},
                                "Pseudo-nitzschia": {"bins": 4, "max": 0, "sum": 0, "modelsAgreed": 0, "modelsRun": 0},
                            },
                        }
                    }
                }
            }
        }
        return fake_opensearch

    def test_response(self, api_client, grid_response):
        response = api_client.get(self.url, dict(DATE_PARAMS, grid_level="0.5"))

        assert response.status_code == 200
        data = response.json()
        assert data["type"] == "FeatureCollection"
        assert data["metadata"]["scoreThresholds"] == [
            {"species": "Karenia", "scoreThreshold": 0.95},
            {"species": "Pseudo-nitzschia", "scoreThreshold": 0.5},
        ]
        feature = data["features"][0]
        assert feature["id"] == "dry4r"
        assert feature["geometry"]["coordinates"] == [-70.0, 44.0]
        karenia = feature["properties"]["maxMeanValues"][0]
        assert karenia["species"] == "Karenia"
        assert karenia["data"][0] == {
            "metricId": "cell_concentration",
            "metricName": "Cell Concentration",
            "maxValue": 500,
            # mean over all 4 Bins in the square, Bins without the species count as 0
            "meanValue": 200.0,
            "units": "cells/L",
            "modelsAgreed": 2,
            "modelsRun": 3,
        }
        assert feature["properties"]["modelAgreement"] == {
            "agreement": "majority",
            "binCount": 4,
            "singleModelBinCount": 1,
            "minModelsRun": 1,
            "maxModelsRun": 3,
        }

    def test_query_uses_species_thresholds(self, api_client, grid_response):
        api_client.get(self.url, dict(DATE_PARAMS, grid_level="0.25"))

        search = grid_response.searches_for(SUMMARY_INDEX_NAME)[0]
        assert script_params(search) == {
            "species": ["Karenia", "Pseudo-nitzschia"],
            # threshold * 100, from TargetSpecies.autoclass_threshold
            "minBuckets": {"Karenia": 95, "Pseudo-nitzschia": 50},
            "agreement": "majority",
            "gridLevel": 0.25,
        }
        must = search["body"]["query"]["bool"]["must"]
        assert {"range": {"sampleTime": {"gte": "2026-08-01", "lte": "2026-08-31"}}} in must

    def test_query_params_override_defaults(self, api_client, grid_response):
        api_client.get(
            self.url,
            dict(DATE_PARAMS, score_gte="0.7", agreement="any", model_id="modelA,modelB"),
        )

        params = script_params(grid_response.searches_for(SUMMARY_INDEX_NAME)[0])
        assert params["minBuckets"] == {"Karenia": 70, "Pseudo-nitzschia": 70}
        assert params["agreement"] == "any"
        assert params["models"] == ["modelA", "modelB"]

    def test_thresholds_below_min_score_are_raised(self, api_client, grid_response, target_species):
        # only images scoring >= 0.5 are stored for the model agreement
        from habhub.core.models import TargetSpecies

        TargetSpecies.objects.filter(species_id="Karenia").update(autoclass_threshold="0.20")

        response = api_client.get(self.url, DATE_PARAMS)
        params = script_params(grid_response.searches_for(SUMMARY_INDEX_NAME)[0])
        assert params["minBuckets"] == {"Karenia": 50, "Pseudo-nitzschia": 50}
        assert response.json()["metadata"]["scoreThresholds"][0] == {"species": "Karenia", "scoreThreshold": 0.5}

        api_client.get(self.url, dict(DATE_PARAMS, score_gte="0.1"))
        params = script_params(grid_response.searches_for(SUMMARY_INDEX_NAME)[1])
        assert params["minBuckets"] == {"Karenia": 50, "Pseudo-nitzschia": 50}

    def test_species_param(self, api_client, grid_response):
        response = api_client.get(self.url, dict(DATE_PARAMS, species="Karenia"))

        params = script_params(grid_response.searches_for(SUMMARY_INDEX_NAME)[0])
        assert params["species"] == ["Karenia"]
        species = [item["species"] for item in response.json()["features"][0]["properties"]["maxMeanValues"]]
        assert species == ["Karenia"]

    @pytest.mark.parametrize("agreement", ["any", "majority", "strict"])
    def test_agreement_options(self, api_client, grid_response, agreement):
        response = api_client.get(self.url, dict(DATE_PARAMS, agreement=agreement))

        assert response.status_code == 200
        assert script_params(grid_response.searches_for(SUMMARY_INDEX_NAME)[0])["agreement"] == agreement
        assert response.json()["features"][0]["properties"]["modelAgreement"]["agreement"] == agreement

    def test_unknown_species(self, api_client, grid_response):
        response = api_client.get(self.url, dict(DATE_PARAMS, species="Karenia,Pseudonitzschia,Unknown"))

        assert response.status_code == 400
        assert "Pseudonitzschia, Unknown" in response.json()["species"]
        assert not grid_response.searches_for(SUMMARY_INDEX_NAME)

    def test_species_param_spaces(self, api_client, grid_response):
        response = api_client.get(self.url, dict(DATE_PARAMS, species="Karenia, Pseudo-nitzschia"))

        assert response.status_code == 200
        assert script_params(grid_response.searches_for(SUMMARY_INDEX_NAME)[0])["species"] == ["Karenia", "Pseudo-nitzschia"]

    def test_invalid_agreement(self, api_client, grid_response):
        # "all" was replaced by "strict"
        response = api_client.get(self.url, dict(DATE_PARAMS, agreement="all"))

        assert response.status_code == 400
        assert "agreement" in response.json()

    def test_empty_results(self, api_client, fake_opensearch, target_species):
        fake_opensearch.responses[SUMMARY_INDEX_NAME] = {"aggregations": {"grid": {"value": {}}}}

        response = api_client.get(self.url, DATE_PARAMS)

        assert response.status_code == 200
        assert response.json()["features"] == []


class TestSpatialGridDetail:
    url = "/api/v2/ifcb-spatial-grid/dry4r/"

    def test_annotated(self, api_client, detail_response):
        detail_response.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response([("BIN1", "Karenia")])
        api_client.get(self.url, dict(DATE_PARAMS, annotated="true"))
        search = detail_response.searches_for(SUMMARY_INDEX_NAME)[0]
        query = search["body"]["query"]["bool"]
        # with the grid square's bounding box
        assert {"terms": {"binPid": ["BIN1"]}} in query["must"]
        assert any("geo_bounding_box" in clause for clause in query["must"])
        assert script_field_params(search)["annotatedSpecies"] == {"BIN1": ["Karenia"]}

    def test_annotated_species_points(self, api_client, detail_response):
        detail_response.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response(
            [("BIN1", "Karenia"), ("BIN2", "Pseudo-nitzschia")]
        )
        # binResult() leaves out the species a Bin isn't annotated as
        bins = detail_response.responses[SUMMARY_INDEX_NAME]["hits"]["hits"]
        for hit in bins:
            species = hit["fields"]["binResult"][0]["species"]
            if hit["fields"]["binPid"][0] == "BIN2":
                del species["Karenia"]
            else:
                del species["Pseudo-nitzschia"]

        data = api_client.get(self.url, dict(DATE_PARAMS, annotated="true")).json()

        karenia, pseudo = data["properties"]["timeseriesData"]
        assert [point["binPid"] for point in karenia["data"]] == ["BIN1"]
        assert [point["binPid"] for point in pseudo["data"]] == ["BIN2"]

    @pytest.fixture
    def detail_response(self, fake_opensearch, target_species):
        karenia = species_result(500, 2, 2)
        none = species_result()
        fake_opensearch.responses[SUMMARY_INDEX_NAME] = hits(
            bin_hit("BIN2", "2026-08-11T12:00:00Z", 44.1, -69.9, {"Karenia": none, "Pseudo-nitzschia": none}),
            bin_hit("BIN1", "2026-08-10T12:00:00Z", 43.9, -70.1, {"Karenia": karenia, "Pseudo-nitzschia": none}),
            # inside the padded bounding box, but snaps to a different grid square
            bin_hit("BIN3", "2026-08-12T12:00:00Z", 44.3, -70.1, {"Karenia": karenia, "Pseudo-nitzschia": none}),
        )
        return fake_opensearch

    def test_response(self, api_client, detail_response):
        response = api_client.get(self.url, DATE_PARAMS)

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "dry4r"
        assert data["geometry"]["coordinates"] == [-70.0, 44.0]
        karenia = data["properties"]["timeseriesData"][0]
        assert karenia["species"] == "Karenia"
        # Bins in the square, ordered by sample time
        assert [point["binPid"] for point in karenia["data"]] == ["BIN1", "BIN2"]
        assert karenia["data"][0] == {
            "sampleTime": "2026-08-10T12:00:00Z",
            "binPid": "BIN1",
            # each Bin's location, to tell fixed and moving platforms apart
            "latitude": 43.9,
            "longitude": -70.1,
            "metrics": [
                {
                    "metricId": "cell_concentration",
                    "metricName": "Cell Concentration",
                    "value": 500,
                    "units": "cells/L",
                }
            ],
            "modelsAgreed": 2,
            "modelsRun": 3,
            "modelsRequired": 2,
        }

    def test_query_bounding_box(self, api_client, detail_response):
        api_client.get(self.url, dict(DATE_PARAMS, grid_level="0.5"))

        must = detail_response.searches_for(SUMMARY_INDEX_NAME)[0]["body"]["query"]["bool"]["must"]
        bbox = next(clause for clause in must if "geo_bounding_box" in clause)
        box = bbox["geo_bounding_box"]["point"]
        assert box["bottom_left"] == pytest.approx([-70.25, 43.75], abs=0.001)
        assert box["top_right"] == pytest.approx([-69.75, 44.25], abs=0.001)

    def add_model_counts(self, detail_response):
        # binResult() with modelCounts for every species
        for hit in detail_response.responses[SUMMARY_INDEX_NAME]["hits"]["hits"]:
            for result in hit["fields"]["binResult"][0]["species"].values():
                result["modelCounts"] = [["modelA", 2, 3], ["modelB", 1, 1]]
                result["agreementCounts"] = {"any": [2, 3], "majority": [1, 1], "strict": [0, 0]}

    def test_model_counts(self, api_client, detail_response):
        self.add_model_counts(detail_response)

        response = api_client.get(self.url, dict(DATE_PARAMS, model_counts="true"))

        assert response.status_code == 200
        search = detail_response.searches_for(SUMMARY_INDEX_NAME)[0]
        assert script_field_params(search)["modelCounts"] is True
        point = response.json()["properties"]["timeseriesData"][0]["data"][0]
        assert point["modelCounts"] == [
            {"modelId": "modelA", "imageCount": 2, "cellCount": 3},
            {"modelId": "modelB", "imageCount": 1, "cellCount": 1},
        ]
        assert point["agreementCounts"]["majority"] == {"imageCount": 1, "cellCount": 1}

    def test_no_model_counts_by_default(self, api_client, detail_response):
        response = api_client.get(self.url, DATE_PARAMS)
        assert "modelCounts" not in script_field_params(detail_response.searches_for(SUMMARY_INDEX_NAME)[0])
        assert "modelCounts" not in response.json()["properties"]["timeseriesData"][0]["data"][0]

    def test_invalid_model_counts(self, api_client, detail_response):
        assert api_client.get(self.url, dict(DATE_PARAMS, model_counts="yes")).status_code == 400

    def test_csv(self, api_client, detail_response, dataset):
        self.add_model_counts(detail_response)

        response = api_client.get(self.url, dict(DATE_PARAMS, format="csv", model_counts="true"))

        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/csv")
        rows = list(csv.DictReader(io.StringIO(response.content.decode())))
        # the square's Bins, oldest first, BIN3 is in another square
        assert [row["bin"] for row in rows] == ["BIN1", "BIN2"]
        assert rows[0]["sample_time"] == "2026-08-10T12:00:00Z"
        assert rows[0]["latitude"] == "43.9"
        assert rows[0]["longitude"] == "-70.1"
        assert rows[0]["Karenia cell_concentration"] == "500"
        assert rows[0]["Karenia image_count"] == "2"
        assert rows[0]["Karenia models_agreed"] == "2"
        assert rows[0]["Karenia modelA image_count"] == "2"
        assert rows[0]["Karenia majority cell_count"] == "1"
        assert rows[1]["Pseudo-nitzschia cell_concentration"] == "0"

    def test_csv_annotated(self, api_client, detail_response):
        detail_response.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response([("BIN1", "Karenia")])
        bins = detail_response.responses[SUMMARY_INDEX_NAME]["hits"]["hits"]
        for hit in bins:
            del hit["fields"]["binResult"][0]["species"]["Pseudo-nitzschia"]

        response = api_client.get(self.url, dict(DATE_PARAMS, format="csv", annotated="true"))

        rows = list(csv.DictReader(io.StringIO(response.content.decode())))
        assert "Pseudo-nitzschia cell_concentration" not in rows[0]
        assert rows[0]["Karenia cell_concentration"] == "500"

    def test_csv_not_found(self, api_client, fake_opensearch, target_species):
        response = api_client.get(self.url, dict(DATE_PARAMS, format="csv"))
        assert response.status_code == 404

    def test_list_has_no_csv(self, api_client, fake_opensearch, target_species):
        response = api_client.get("/api/v2/ifcb-spatial-grid/", dict(DATE_PARAMS, format="csv"))
        assert response.status_code == 404
        assert not fake_opensearch.searches_for(SUMMARY_INDEX_NAME)

    def test_invalid_geohash(self, api_client, detail_response):
        assert api_client.get("/api/v2/ifcb-spatial-grid/ab!!c/", DATE_PARAMS).status_code == 404

    def test_square_without_bins(self, api_client, fake_opensearch, target_species):
        assert api_client.get(self.url, DATE_PARAMS).status_code == 404


def annotated_species_response(pairs, name="bin", field="binPid"):
    """
    Fake composite aggregation of the annotations index by binPid (or imagePid)
    and species, records the requests. pairs are (pid, species).
    """
    requests = []

    def search(body):
        requests.append(body)
        composite = body["aggs"]["values"]["composite"]
        assert composite["sources"] == [
            {name: {"terms": {"field": field}}},
            {"species": {"terms": {"field": "species"}}},
        ]
        values = sorted(pairs)
        after = composite.get("after")
        if after is not None:
            values = [value for value in values if value > (after[name], after["species"])]
        page = values[: composite["size"]]
        result = {"buckets": [{"key": {name: pid, "species": species}} for pid, species in page]}
        if page:
            result["after_key"] = {name: page[-1][0], "species": page[-1][1]}
        return {"aggregations": {"values": result}}

    search.requests = requests
    return search


class TestBins:
    @pytest.fixture
    def bin_responses(self, fake_opensearch, target_species, dataset):
        # 3 Karenia images count: image 3 found by 2 models, images 1 and 2 by 1
        karenia = species_result(719, 3, 2, images=[[1, 1, 96], [2, 1, 99], [3, 2, 97]])
        none = species_result(images=[])
        self.bins = [
            bin_hit("BIN1", "2026-08-10T12:00:00Z", 43.9, -70.1, {"Karenia": karenia, "Pseudo-nitzschia": none}),
            bin_hit("BIN2", "2026-08-11T12:00:00Z", 44.1, -69.9, {"Karenia": none, "Pseudo-nitzschia": none}, dataset="mvco"),
        ]

        def summary_response(body):
            # the detail views look up one Bin by pid, and binResult() only
            # returns the images if they're requested
            terms = [clause["term"]["binPid"] for clause in body["query"]["bool"]["must"] if "binPid" in clause.get("term", {})]
            # the annotated filter
            for clause in body["query"]["bool"]["must"]:
                if "binPid" in clause.get("terms", {}):
                    terms.extend(clause["terms"]["binPid"] or ["(none)"])
            params = body["script_fields"]["binResult"]["script"]["params"]
            include_images = params.get("includeImages")
            results = []
            for item in self.bins:
                if terms and item["fields"]["binPid"][0] not in terms:
                    continue
                item = copy.deepcopy(item)
                species = item["fields"]["binResult"][0]["species"]
                if not include_images:
                    for result in species.values():
                        result.pop("images", None)
                # like binResult(), only the species the Bin is annotated as
                if "annotatedSpecies" in params:
                    annotated = params["annotatedSpecies"].get(item["fields"]["binPid"][0], [])
                    for key in list(species):
                        if key not in annotated:
                            del species[key]
                results.append(item)
            return hits(*results)

        fake_opensearch.responses[SUMMARY_INDEX_NAME] = summary_response
        return fake_opensearch

    def test_list(self, api_client, bin_responses, dataset):
        response = api_client.get("/api/v2/ifcb-bins/", DATE_PARAMS)

        assert response.status_code == 200
        data = response.json()
        assert data["metadata"]["agreement"] == "majority"
        # newest first
        assert [feature["id"] for feature in data["features"]] == ["BIN2", "BIN1"]
        properties = data["features"][1]["properties"]
        assert properties["pid"] == "BIN1"
        # the HABhub Dataset id, None for Datasets that aren't in the database
        assert properties["dataset"] == dataset.id
        assert data["features"][0]["properties"]["dataset"] is None
        assert properties["mlAnalyzed"] == 4.17
        assert properties["speciesFound"] == ["Karenia"]
        assert properties["cellConcentrationData"][0] == {
            "species": "Karenia",
            "cellConcentration": 719,
            "imageCount": 3,
            "cellCount": 3,
            "modelsAgreed": 2,
        }
        # images are only requested in the detail view
        assert "includeImages" not in script_field_params(bin_responses.searches_for(SUMMARY_INDEX_NAME)[0])

    def test_list_not_paginated_by_default(self, api_client, bin_responses):
        data = api_client.get("/api/v2/ifcb-bins/", DATE_PARAMS).json()
        assert "count" not in data
        assert len(data["features"]) == 2

    def test_list_pages(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, page_size=1))
        data = response.json()
        assert data["count"] == 2
        assert [feature["id"] for feature in data["features"]] == ["BIN2"]
        assert "page=2" in data["next"]
        assert data["previous"] is None

        page_2 = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, page_size=1, page=2)).json()
        assert [feature["id"] for feature in page_2["features"]] == ["BIN1"]
        assert page_2["next"] is None
        # the pages share one Opensearch query
        assert len(bin_responses.searches_for(SUMMARY_INDEX_NAME)) == 1

    def test_page_links_use_public_url(self, api_client, bin_responses, settings):
        # production requests arrive with the load balancer as the host
        settings.ALLOWED_HOSTS = ["habhub-lb.elb.amazonaws.com"]
        settings.PUBLIC_API_URL = "https://habhub-api.whoi.edu"
        response = api_client.get(
            "/api/v2/ifcb-bins/",
            dict(DATE_PARAMS, page_size=1),
            HTTP_HOST="habhub-lb.elb.amazonaws.com",
        )
        assert response.json()["next"].startswith("https://habhub-api.whoi.edu/api/v2/ifcb-bins/?")
        page_2 = api_client.get(
            "/api/v2/ifcb-bins/",
            dict(DATE_PARAMS, page_size=1, page=2),
            HTTP_HOST="habhub-lb.elb.amazonaws.com",
        ).json()
        assert page_2["previous"].startswith("https://habhub-api.whoi.edu/api/v2/ifcb-bins/?")

    def add_model_counts(self):
        # binResult() with modelCounts, Karenia in BIN1
        karenia = self.bins[0]["fields"]["binResult"][0]["species"]["Karenia"]
        karenia["modelCounts"] = [["modelA", 2, 3], ["modelB", 2, 2], ["modelC", 0, 0]]
        karenia["agreementCounts"] = {"any": [3, 4], "majority": [1, 2], "strict": [0, 0]}
        for item in self.bins:
            for name, result in item["fields"]["binResult"][0]["species"].items():
                result.setdefault("modelCounts", [["modelA", 0, 0]])
                result.setdefault("agreementCounts", {"any": [0, 0], "majority": [0, 0], "strict": [0, 0]})

    def test_model_counts(self, api_client, bin_responses):
        self.add_model_counts()
        response = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, model_counts="true"))

        assert response.status_code == 200
        assert script_field_params(bin_responses.searches_for(SUMMARY_INDEX_NAME)[0])["modelCounts"] is True
        karenia = response.json()["features"][1]["properties"]["cellConcentrationData"][0]
        # a list, so the model IDs aren't camelCased
        assert karenia["modelCounts"] == [
            {"modelId": "modelA", "imageCount": 2, "cellCount": 3},
            {"modelId": "modelB", "imageCount": 2, "cellCount": 2},
            {"modelId": "modelC", "imageCount": 0, "cellCount": 0},
        ]
        assert karenia["agreementCounts"] == {
            "any": {"imageCount": 3, "cellCount": 4},
            "majority": {"imageCount": 1, "cellCount": 2},
            "strict": {"imageCount": 0, "cellCount": 0},
        }

    def test_model_counts_off_by_default(self, api_client, bin_responses):
        data = api_client.get("/api/v2/ifcb-bins/", DATE_PARAMS).json()

        assert "modelCounts" not in script_field_params(bin_responses.searches_for(SUMMARY_INDEX_NAME)[0])
        assert "modelCounts" not in data["features"][0]["properties"]["cellConcentrationData"][0]

    def test_model_counts_invalid(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, model_counts="yes"))

        assert response.status_code == 400
        assert "modelCounts" in response.json()

    def test_model_counts_detail(self, api_client, bin_responses):
        self.add_model_counts()
        data = api_client.get("/api/v2/ifcb-bins/BIN1/", {"model_counts": "true"}).json()

        karenia = data["properties"]["cellConcentrationData"][0]
        assert karenia["agreementCounts"]["majority"] == {"imageCount": 1, "cellCount": 2}

    def test_csv(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, format="csv"))

        assert response.status_code == 200
        assert response["Content-Type"].startswith("text/csv")
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        assert rows[0] == [
            "sample_time", "latitude", "longitude", "bin", "dataset_id", "ml_analyzed",
            "models_run", "models_required",
            "Karenia cell_concentration", "Karenia image_count", "Karenia cell_count", "Karenia models_agreed",
            "Pseudo-nitzschia cell_concentration", "Pseudo-nitzschia image_count",
            "Pseudo-nitzschia cell_count", "Pseudo-nitzschia models_agreed",
        ]
        # newest first, like the JSON list
        assert [row[3] for row in rows[1:]] == ["BIN2", "BIN1"]
        assert rows[2][:8] == ["2026-08-10T12:00:00Z", "43.9", "-70.1", "BIN1", "harpswell", "4.17", "3", "2"]
        assert rows[2][8:12] == ["719", "3", "3", "2"]

    def test_csv_model_counts(self, api_client, bin_responses):
        self.add_model_counts()
        response = api_client.get(
            "/api/v2/ifcb-bins/", dict(DATE_PARAMS, format="csv", model_counts="true", species="Karenia")
        )

        rows = list(csv.reader(io.StringIO(response.content.decode())))
        header = rows[0]
        assert header[8:] == [
            "Karenia cell_concentration", "Karenia image_count", "Karenia cell_count", "Karenia models_agreed",
            "Karenia modelA image_count", "Karenia modelB image_count", "Karenia modelC image_count",
            "Karenia any image_count", "Karenia any cell_count",
            "Karenia majority image_count", "Karenia majority cell_count",
            "Karenia strict image_count", "Karenia strict cell_count",
        ]
        bin1 = dict(zip(header, rows[2]))
        assert bin1["Karenia modelA image_count"] == "2"
        assert bin1["Karenia majority image_count"] == "1"
        assert bin1["Karenia any cell_count"] == "4"
        # modelB and modelC weren't run on BIN2
        bin2 = dict(zip(header, rows[1]))
        assert bin2["Karenia modelA image_count"] == "0"
        assert bin2["Karenia modelB image_count"] == ""

    def test_csv_bookmark_not_paginated(self, api_client, bin_responses):
        bookmark = self.make_bookmark()
        response = api_client.get("/api/v2/ifcb-bins/", {"bookmark": bookmark.pk, "format": "csv", "page_size": 1})

        rows = list(csv.reader(io.StringIO(response.content.decode())))
        # every Bin, not one page
        assert len(rows) == 3

    def test_csv_error(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, format="csv", agreement="most"))

        assert response.status_code == 400
        assert "agreement" in response.content.decode()

    def make_bookmark(self, **fields):
        return MapBookmark.objects.create(
            **dict(
                {
                    "start_date": datetime.datetime(2026, 6, 1, tzinfo=datetime.UTC),
                    "end_date": datetime.datetime(2026, 7, 31, tzinfo=datetime.UTC),
                    "species": ["Karenia", "Removed_species"],
                    "data_layers": ["cell_concentration_spatialgrid_layer"],
                    "latitude": 42.89,
                    "longitude": -69.75,
                    "zoom": 6.7,
                    "seasonal": True,
                    "agreement": "strict",
                },
                **fields,
            )
        )

    def test_bookmark(self, api_client, bin_responses):
        bookmark = self.make_bookmark()
        response = api_client.get("/api/v2/ifcb-bins/", {"bookmark": bookmark.pk})

        assert response.status_code == 200
        data = response.json()
        # bookmark lists are always paginated
        assert data["count"] == 2
        assert data["metadata"]["bookmark"] == bookmark.pk
        assert data["metadata"]["filters"] == {
            "startDate": "2026-06-01",
            "endDate": "2026-07-31",
            "seasonal": "true",
            "excludeMonthRange": "false",
            "agreement": "strict",
            # removed species are skipped
            "species": "Karenia",
        }

        search = bin_responses.searches_for(SUMMARY_INDEX_NAME)[0]
        params = script_field_params(search)
        assert params["agreement"] == "strict"
        assert params["species"] == ["Karenia"]
        # the seasonal date filter
        date_query = search["body"]["query"]["bool"]["must"][0]["bool"]
        assert date_query["filter"] == [
            {"range": {"sampleTime": {"gte": "2026-06-01", "lte": "2026-07-31"}}}
        ]

    def test_bookmark_bounding_box(self, api_client, bin_responses):
        bookmark = self.make_bookmark(bbox_sw=[-70.5, 43.5], bbox_ne=[-69.5, 44.5])
        data = api_client.get("/api/v2/ifcb-bins/", {"bookmark": bookmark.pk}).json()
        assert data["metadata"]["filters"]["bboxSw"] == "-70.5,43.5"
        assert data["metadata"]["filters"]["bboxNe"] == "-69.5,44.5"
        query = bin_responses.searches_for(SUMMARY_INDEX_NAME)[0]["body"]["query"]["bool"]
        assert query["filter"] == {
            "geo_bounding_box": {
                "point": {"bottom_left": [-70.5, 43.5], "top_right": [-69.5, 44.5]}
            }
        }

    def test_bookmark_without_bounding_box(self, api_client, bin_responses):
        bookmark = self.make_bookmark()
        data = api_client.get("/api/v2/ifcb-bins/", {"bookmark": bookmark.pk}).json()
        assert "bboxSw" not in data["metadata"]["filters"]
        query = bin_responses.searches_for(SUMMARY_INDEX_NAME)[0]["body"]["query"]["bool"]
        assert "filter" not in query

    def test_bookmark_params_can_be_overridden(self, api_client, bin_responses):
        bookmark = self.make_bookmark()
        data = api_client.get("/api/v2/ifcb-bins/", {"bookmark": bookmark.pk, "agreement": "any"}).json()
        assert data["metadata"]["agreement"] == "any"
        assert script_field_params(bin_responses.searches_for(SUMMARY_INDEX_NAME)[0])["agreement"] == "any"

    def test_relative_date_bookmark(self, api_client, bin_responses):
        bookmark = self.make_bookmark(relative_date_range=30, seasonal=False)
        filters = api_client.get("/api/v2/ifcb-bins/", {"bookmark": bookmark.pk}).json()["metadata"]["filters"]
        today = timezone.now().date()
        assert filters["endDate"] == today.isoformat()
        assert filters["startDate"] == (today - datetime.timedelta(days=30)).isoformat()

    def test_unknown_bookmark(self, api_client, bin_responses):
        assert api_client.get("/api/v2/ifcb-bins/", {"bookmark": 999}).status_code == 404
        assert api_client.get("/api/v2/ifcb-bins/", {"bookmark": "abc"}).status_code == 404

    def test_bookmark_without_target_species(self, api_client, bin_responses):
        bookmark = self.make_bookmark(species=["Removed_species"])
        assert api_client.get("/api/v2/ifcb-bins/", {"bookmark": bookmark.pk}).status_code == 400

    def test_retrieve(self, api_client, bin_responses):
        # date params don't apply to a single Bin
        response = api_client.get("/api/v2/ifcb-bins/BIN1/", {"start_date": "2020-01-01"})

        assert response.status_code == 200
        search = bin_responses.searches_for(SUMMARY_INDEX_NAME)[0]
        assert search["body"]["query"] == {"bool": {"must": [{"term": {"binPid": "BIN1"}}]}}
        assert script_field_params(search)["includeImages"] is True
        # the images come from binResult(), not the image level index
        assert not bin_responses.searches_for(SCORES_INDEX_NAME)

        properties = response.json()["properties"]
        karenia, pseudo_nitzschia = properties["cellConcentrationData"]
        # most models first, then highest score
        assert karenia["imageNumbers"] == ["BIN1_00003", "BIN1_00002", "BIN1_00001"]
        assert karenia["imageCount"] == 3
        assert pseudo_nitzschia["imageNumbers"] == []
        assert properties["agreement"] == "majority"

    def test_retrieve_unknown_bin(self, api_client, fake_opensearch, target_species):
        assert api_client.get("/api/v2/ifcb-bins/NOT_A_BIN/").status_code == 404

    def test_species_images(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Karenia"})

        assert response.status_code == 200
        data = response.json()
        assert data["bin"] == {
            "pid": "BIN1",
            "datasetId": "harpswell",
            "datasetLink": "https://ifcb.example.org",
        }
        assert data["species"] == "Karenia"
        assert data["images"] == [
            "https://ifcb.example.org/harpswell/BIN1_00003.png",
            "https://ifcb.example.org/harpswell/BIN1_00002.png",
            "https://ifcb.example.org/harpswell/BIN1_00001.png",
        ]
        assert data["imageTotal"] == 3
        assert data["modelsAgreed"] == 2

    def test_species_images_limit(self, api_client, bin_responses):
        images = [[n, 1, 99] for n in range(55)]
        karenia = self.bins[0]["fields"]["binResult"][0]["species"]["Karenia"]
        karenia.update(species_result(8393, 55, 1, images=images))

        data = api_client.get("/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Karenia"}).json()

        # 50 images by default
        assert len(data["images"]) == 50
        assert data["imageTotal"] == 55

        data = api_client.get(
            "/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Karenia", "limit": "all"}
        ).json()
        assert len(data["images"]) == 55
        data = api_client.get(
            "/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Karenia", "limit": 5}
        ).json()
        # the most certain images first
        assert [image.rsplit("_", 1)[1] for image in data["images"]] == [
            "00000.png", "00001.png", "00002.png", "00003.png", "00004.png"
        ]

    @pytest.mark.parametrize("limit", ["0", "-1", "abc", "1.5"])
    def test_species_images_invalid_limit(self, api_client, bin_responses, limit):
        response = api_client.get(
            "/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Karenia", "limit": limit}
        )
        assert response.status_code == 400
        assert "limit" in response.json()

    def test_species_images_default_dashboard(self, api_client, bin_responses):
        # BIN2's Dataset isn't in the HABhub database
        data = api_client.get("/api/v2/ifcb-bins/BIN2/get_species_images/", {"species": "Karenia"}).json()

        assert data["bin"]["datasetLink"] == "https://habon-ifcb.whoi.edu"

    def test_species_images_display_name(self, api_client, bin_responses, target_species):
        # get_species_images accepts the display name, not only the species ID
        from habhub.core.models import TargetSpecies

        TargetSpecies.objects.filter(species_id="Karenia").update(display_name="Karenia brevis")

        response = api_client.get("/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Karenia brevis"})

        assert response.status_code == 200
        assert response.json()["species"] == "Karenia brevis"

    def test_bins_unknown_species(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/BIN1/", {"species": "Karenia_brevis"})

        assert response.status_code == 400

    def test_species_images_unknown_species(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Unknown"})

        assert response.status_code == 400


    def test_list_annotated(self, api_client, bin_responses):
        response = annotated_species_response([("BIN1", "Karenia")])
        bin_responses.responses[ANNOTATIONS_INDEX_NAME] = response

        data = api_client.get(
            "/api/v2/ifcb-bins/",
            dict(DATE_PARAMS, annotated="true", annotation_status="validated", dataset_id="harpswell"),
        ).json()

        # only the Bins with annotations are requested from the summary index
        search = bin_responses.searches_for(SUMMARY_INDEX_NAME)[0]
        query = search["body"]["query"]["bool"]
        assert {"terms": {"binPid": ["BIN1"]}} in query["must"]
        # each Bin only has results for the species it's annotated as
        assert script_field_params(search)["annotatedSpecies"] == {"BIN1": ["Karenia"]}
        assert [feature["id"] for feature in data["features"]] == ["BIN1"]
        # the annotations use the request's date and dataset filters and status
        filters = response.requests[0]["query"]["bool"]["filter"]
        assert {"terms": {"status": ["validated"]}} in filters
        assert {"terms": {"species": ["Karenia", "Pseudo-nitzschia"]}} in filters
        assert {"terms": {"datasetId": ["harpswell"]}} in filters
        assert any("sampleTime" in clause.get("range", {}) for clause in filters)

    def test_list_annotated_pages_through_values(self, api_client, bin_responses, monkeypatch):
        from habhub.ifcb_datasets.api2.views import IfcbBinViewSet

        monkeypatch.setattr(IfcbBinViewSet, "annotated_page_size", 2)
        response = annotated_species_response(
            [("BIN1", "Karenia"), ("BIN2", "Karenia"), ("BIN2", "Pseudo-nitzschia"), ("BIN3", "Karenia")]
        )
        bin_responses.responses[ANNOTATIONS_INDEX_NAME] = response
        api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, annotated="true"))
        query = bin_responses.searches_for(SUMMARY_INDEX_NAME)[0]["body"]["query"]["bool"]
        assert {"terms": {"binPid": ["BIN1", "BIN2", "BIN3"]}} in query["must"]

    def test_list_annotated_without_annotations(self, api_client, bin_responses):
        bin_responses.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response([])
        data = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, annotated="true")).json()
        query = bin_responses.searches_for(SUMMARY_INDEX_NAME)[0]["body"]["query"]["bool"]
        assert {"terms": {"binPid": []}} in query["must"]
        assert data["features"] == []

    def test_list_annotated_species(self, api_client, bin_responses):
        bin_responses.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response(
            [("BIN1", "Karenia"), ("BIN2", "Pseudo-nitzschia")]
        )

        data = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, annotated="true")).json()
        species = {
            feature["id"]: [item["species"] for item in feature["properties"]["cellConcentrationData"]]
            for feature in data["features"]
        }
        assert species == {"BIN1": ["Karenia"], "BIN2": ["Pseudo-nitzschia"]}

        # CSV leaves the columns of the species a Bin isn't annotated as empty
        response = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, annotated="true", format="csv"))
        rows = {row["bin"]: row for row in csv.DictReader(io.StringIO(response.content.decode()))}
        assert rows["BIN1"]["Karenia cell_concentration"] == "719"
        assert rows["BIN1"]["Pseudo-nitzschia cell_concentration"] == ""
        assert rows["BIN2"]["Karenia cell_concentration"] == ""
        assert rows["BIN2"]["Pseudo-nitzschia cell_concentration"] == "0"

    def test_detail_ignores_annotated(self, api_client, bin_responses):
        api_client.get("/api/v2/ifcb-bins/BIN1/", dict(DATE_PARAMS, annotated="true"))
        # only the annotation counts are fetched, not the annotated Bins
        assert not any("aggs" in search["body"] for search in bin_responses.searches_for(ANNOTATIONS_INDEX_NAME))
        assert "annotatedSpecies" not in script_field_params(bin_responses.searches_for(SUMMARY_INDEX_NAME)[0])

    def test_list_not_annotated_by_default(self, api_client, bin_responses):
        api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, annotated="false"))
        assert not bin_responses.searches_for(ANNOTATIONS_INDEX_NAME)

    def test_list_invalid_annotated(self, api_client, bin_responses):
        response = api_client.get("/api/v2/ifcb-bins/", dict(DATE_PARAMS, annotated="yes"))
        assert response.status_code == 400

    @pytest.fixture
    def annotations(self, bin_responses):
        def annotation(image_number, status, species, taxon_name, object_id):
            return {
                "imagePid": f"BIN1_{image_number:05}",
                "binPid": "BIN1",
                "imageNumber": image_number,
                "datasetId": "harpswell",
                "status": status,
                "species": species,
                "taxonId": 100 + object_id,
                "taxonName": taxon_name,
                "taxonLineage": [taxon_name],
                "annotatedAt": "2026-02-12T00:00:00",
                "projectId": 20740,
                "objectId": object_id,
            }

        self.annotations = [
            annotation(1, "validated", "Karenia", "Karenia mikimotoi<Karenia", 1),
            annotation(3, "dubious", "Karenia", "Karenia", 2),
            annotation(7, "validated", None, "Guinardia delicatula", 3),
        ]

        def annotations_response(body):
            results = []
            for item in self.annotations:
                matches = True
                for clause in body["query"]["bool"]["filter"]:
                    kind, condition = next(iter(clause.items()))
                    field, value = next(iter(condition.items()))
                    values = value if kind == "terms" else [value]
                    matches = matches and item[field] in values
                if matches:
                    results.append({"_source": item})
            return {"hits": {"hits": results}}

        bin_responses.responses[ANNOTATIONS_INDEX_NAME] = annotations_response
        return bin_responses

    def test_retrieve_annotation_counts(self, api_client, annotations):
        properties = api_client.get("/api/v2/ifcb-bins/BIN1/").json()["properties"]
        assert properties["annotations"] == {"validated": 2, "dubious": 1}
        karenia, pseudo_nitzschia = properties["cellConcentrationData"]
        assert karenia["annotations"] == {"validated": 1, "dubious": 1}
        assert pseudo_nitzschia["annotations"] == {"validated": 0, "dubious": 0}

        # missing indexes return no annotations instead of an error
        search = annotations.searches_for(ANNOTATIONS_INDEX_NAME)[0]
        assert search["kwargs"]["ignore_unavailable"] is True

    def test_retrieve_annotation_status_filter(self, api_client, annotations):
        properties = api_client.get("/api/v2/ifcb-bins/BIN1/", {"annotation_status": "dubious"}).json()["properties"]
        assert properties["annotations"] == {"validated": 0, "dubious": 1}

    def test_invalid_annotation_status(self, api_client, annotations):
        for url in ("/api/v2/ifcb-bins/BIN1/", "/api/v2/ifcb-bins/BIN1/get_annotations/"):
            response = api_client.get(url, {"annotation_status": "predicted"})
            assert response.status_code == 400, url
            assert "annotationStatus" in response.json()

    def test_retrieve_without_annotations(self, api_client, bin_responses):
        # Bins without annotations
        properties = api_client.get("/api/v2/ifcb-bins/BIN1/").json()["properties"]
        assert properties["annotations"] == {"validated": 0, "dubious": 0}

    def test_retrieve_when_annotations_fail(self, api_client, bin_responses):
        def fail(body):
            raise RuntimeError("Opensearch error")

        bin_responses.responses[ANNOTATIONS_INDEX_NAME] = fail
        response = api_client.get("/api/v2/ifcb-bins/BIN1/")
        assert response.status_code == 200
        assert response.json()["properties"]["annotations"] is None

    def test_species_images_annotations(self, api_client, annotations):
        data = api_client.get("/api/v2/ifcb-bins/BIN1/get_species_images/", {"species": "Karenia"}).json()
        # in the same order as the images, BIN1_00002 isn't annotated
        assert [annotation["imagePid"] for annotation in data["annotations"]] == ["BIN1_00003", "BIN1_00001"]
        assert data["annotations"][0]["status"] == "dubious"
        assert data["annotations"][1] == {
            "imagePid": "BIN1_00001",
            "datasetId": "harpswell",
            "status": "validated",
            "species": "Karenia",
            "taxonId": 101,
            "taxonName": "Karenia mikimotoi<Karenia",
            "taxonLineage": ["Karenia mikimotoi<Karenia"],
            "annotatedAt": "2026-02-12T00:00:00",
            "ecotaxaProjectId": 20740,
            "ecotaxaObjectId": 1,
        }
        # only the returned images are looked up
        search = annotations.searches_for(ANNOTATIONS_INDEX_NAME)[0]
        assert {"terms": {"imagePid": ["BIN1_00003", "BIN1_00002", "BIN1_00001"]}} in search["body"]["query"]["bool"]["filter"]

    def test_get_annotations(self, api_client, annotations):
        response = api_client.get("/api/v2/ifcb-bins/BIN1/get_annotations/")
        assert response.status_code == 200
        data = response.json()
        assert data["bin"] == {"pid": "BIN1", "datasetId": "harpswell", "datasetLink": "https://ifcb.example.org"}
        assert data["statuses"] == ["validated", "dubious"]
        assert data["counts"] == {"validated": 2, "dubious": 1}
        assert [annotation["imagePid"] for annotation in data["annotations"]] == ["BIN1_00001", "BIN1_00003", "BIN1_00007"]
        assert data["annotations"][0]["image"] == "https://ifcb.example.org/harpswell/BIN1_00001.png"
        # annotations of categories that aren't a TargetSpecies are included
        assert data["annotations"][2]["species"] is None

    def test_get_annotations_filters(self, api_client, annotations):
        data = api_client.get(
            "/api/v2/ifcb-bins/BIN1/get_annotations/",
            {"species": "Karenia", "annotation_status": "validated"},
        ).json()
        assert [annotation["imagePid"] for annotation in data["annotations"]] == ["BIN1_00001"]
        assert data["counts"] == {"validated": 1, "dubious": 0}
        assert api_client.get("/api/v2/ifcb-bins/BIN1/get_annotations/", {"species": "Nope"}).status_code == 400

    def test_get_annotations_unknown_bin(self, api_client, annotations):
        data = api_client.get("/api/v2/ifcb-bins/NOT_A_BIN/get_annotations/").json()
        assert data["annotations"] == []
        assert data["bin"]["datasetId"] is None


class TestFixedMetrics:
    url = "/api/v2/ifcb-fixed-metrics/"

    def test_missing_params(self, api_client, fake_opensearch):
        response = api_client.get(self.url)

        assert response.status_code == 400

    def test_unknown_dataset(self, api_client, fake_opensearch):
        response = api_client.get(self.url, {"dataset_id": "unknown", "species": "Karenia"})

        assert response.status_code == 404

    def test_cell_concentration(self, api_client, fake_opensearch, dataset):
        fake_opensearch.responses[SCORES_INDEX_NAME] = {
            "aggregations": {
                "species-agg": {
                    "buckets": [
                        {
                            "key": "Karenia",
                            "bin-agg": {
                                "buckets": [
                                    {
                                        "key": "BIN1",
                                        "doc_count": 10,
                                        "mlAnalyzed": {"value": 5.0},
                                        "hits": {
                                            "hits": {
                                                "hits": [
                                                    {
                                                        "_source": {
                                                            "sampleTime": "2026-08-10T12:00:00Z",
                                                            "mlAnalyzed": 5.0,
                                                            "point": [-70.1, 43.9],
                                                        }
                                                    }
                                                ]
                                            }
                                        },
                                    }
                                ]
                            },
                        }
                    ]
                }
            }
        }

        response = api_client.get(self.url, {"dataset_id": "harpswell", "species": "Karenia"})

        assert response.status_code == 200
        timeseries = response.json()["properties"]["timeseriesData"]
        assert timeseries[0]["species"] == "Karenia"
        point = timeseries[0]["data"][0]
        assert point["binPid"] == "BIN1"
        # 10 images / 5 mL * 1000
        assert point["metrics"][0]["value"] == 2000


class TestSpeciesScores:
    def test_list(self, api_client, fake_opensearch):
        fake_opensearch.responses[SCORES_INDEX_NAME] = {
            "hits": {
                "total": {"value": 1},
                "hits": [{"_source": {"binPid": "BIN1", "species": "Karenia", "score": 0.97}, "sort": [1786363200000]}],
            }
        }

        response = api_client.get("/api/v2/ifcb-species-scores/", {"species": "Karenia"})

        assert response.status_code == 200
        data = response.json()
        assert data["totalHits"] == 1
        assert data["page"] == 1
        assert data["links"] == {"next": None, "previous": None}
        # the camelCase renderer turns Opensearch's "_source" into "Source"
        assert data["results"][0]["Source"]["binPid"] == "BIN1"


    def test_list_annotated(self, api_client, fake_opensearch):
        fake_opensearch.responses[SCORES_INDEX_NAME] = {"hits": {"total": {"value": 0}, "hits": []}}
        response = annotated_species_response(
            [("BIN1_00003", "Karenia"), ("BIN1_00007", "Karenia")], name="image", field="imagePid"
        )
        fake_opensearch.responses[ANNOTATIONS_INDEX_NAME] = response

        result = api_client.get(
            "/api/v2/ifcb-species-scores/",
            {"species": "Karenia,Karenia_TAG_2cell", "score_gte": "0.9", "annotated": "true"},
        )

        assert result.status_code == 200
        query = fake_opensearch.searches_for(SCORES_INDEX_NAME)[0]["body"]["query"]["bool"]
        # records of the images annotated as the record's species, tagged labels
        # count as their species
        assert {
            "bool": {
                "should": [
                    {
                        "bool": {
                            "filter": [
                                {"terms": {"imagePid": ["BIN1_00003", "BIN1_00007"]}},
                                {
                                    "bool": {
                                        "should": [
                                            {"term": {"species": "Karenia"}},
                                            {"prefix": {"species": "Karenia_TAG_"}},
                                        ],
                                        "minimum_should_match": 1,
                                    }
                                },
                            ]
                        }
                    }
                ],
                "minimum_should_match": 1,
            }
        } in query["must"]
        # only annotations of the requested species, the score filter is for the
        # classifier results
        filters = response.requests[0]["query"]["bool"]["filter"]
        assert {"terms": {"species": ["Karenia"]}} in filters
        assert not any("score" in clause.get("range", {}) for clause in filters)
        assert {"terms": {"status": ["validated", "dubious"]}} in filters

    def test_list_annotated_any_species(self, api_client, fake_opensearch):
        fake_opensearch.responses[SCORES_INDEX_NAME] = {"hits": {"total": {"value": 0}, "hits": []}}
        response = annotated_species_response(
            [("BIN1_00003", "Karenia"), ("BIN1_00007", "Pseudo-nitzschia")], name="image", field="imagePid"
        )
        fake_opensearch.responses[ANNOTATIONS_INDEX_NAME] = response

        api_client.get("/api/v2/ifcb-species-scores/", {"annotated": "true"})

        # without a species param, any TargetSpecies annotation
        assert {"exists": {"field": "species"}} in response.requests[0]["query"]["bool"]["filter"]
        query = fake_opensearch.searches_for(SCORES_INDEX_NAME)[0]["body"]["query"]["bool"]
        annotated = query["must"][-1]["bool"]["should"]
        assert [clause["bool"]["filter"][0] for clause in annotated] == [
            {"terms": {"imagePid": ["BIN1_00003"]}},
            {"terms": {"imagePid": ["BIN1_00007"]}},
        ]

    def test_list_annotated_error(self, api_client, fake_opensearch):
        def fail(body):
            raise RuntimeError("Opensearch error")

        fake_opensearch.responses[ANNOTATIONS_INDEX_NAME] = fail
        result = api_client.get("/api/v2/ifcb-species-scores/", {"annotated": "true"})
        assert result.status_code == 502

    def test_list_too_many_annotated(self, api_client, fake_opensearch, monkeypatch):
        from habhub.ifcb_datasets.api2.views import SpeciesScoresIndexViewSet

        monkeypatch.setattr(SpeciesScoresIndexViewSet, "max_annotated_values", 2)
        fake_opensearch.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response(
            [("A", "Karenia"), ("B", "Karenia"), ("C", "Karenia")], name="image", field="imagePid"
        )
        result = api_client.get("/api/v2/ifcb-species-scores/", {"annotated": "true"})
        assert result.status_code == 400


    @pytest.fixture
    def score_documents(self, fake_opensearch):
        # 2 Bins with the same sampleTime for all their images, like real Bins:
        # 130 + 120 images, 1 document per image per model. More than a page has
        # the same sampleTime, so the sort needs the imagePid/modelId tiebreaker.
        documents = [
            {
                "_id": f"{bin_pid}_{image:05}_{model}",
                "_source": {"binPid": bin_pid, "imagePid": f"{bin_pid}_{image:05}", "modelId": model},
                "sort": [sample_time, f"{bin_pid}_{image:05}", model],
            }
            for bin_pid, sample_time, images in (("BIN1", 1781309443000, 65), ("BIN2", 1781309731000, 60))
            for image in range(1, images + 1)
            for model in ("modelA", "modelB")
        ]

        def search(body):
            # search_after on the sort values, like Opensearch. The cursor values
            # are strings from the query params
            descending = body["sort"][0]["sampleTime"]["order"] == "desc"
            ordered = sorted(documents, key=lambda doc: doc["sort"], reverse=descending)
            if "search_after" in body:
                after = body["search_after"]
                after = [int(after[0])] + after[1:]
                ordered = [
                    doc for doc in ordered
                    if (doc["sort"] < after if descending else doc["sort"] > after)
                ]
            return {"hits": {"total": {"value": len(documents)}, "hits": copy.deepcopy(ordered[: body["size"]])}}

        fake_opensearch.responses[SCORES_INDEX_NAME] = search
        return documents

    @staticmethod
    def follow(api_client, link):
        # get a next/previous link on the test client
        path = "/" + link.split("/", 3)[3]
        return api_client.get(path).json()

    def test_pages_through_every_document(self, api_client, score_documents):
        data = api_client.get("/api/v2/ifcb-species-scores/", {"page_size": 100}).json()
        ids = []
        pages = 0
        while True:
            pages += 1
            ids.extend(result["Id"] for result in data["results"])
            if not data["links"]["next"]:
                break
            data = self.follow(api_client, data["links"]["next"])
            assert data["page"] == pages + 1
            # the links keep the page size
            assert data["pageSize"] == 100

        # no documents skipped or repeated, even within a Bin
        assert ids == [doc["_id"] for doc in score_documents]
        assert pages == 3

    def test_sort_is_unique(self, api_client, score_documents, fake_opensearch):
        api_client.get("/api/v2/ifcb-species-scores/")
        assert fake_opensearch.searches_for(SCORES_INDEX_NAME)[0]["body"]["sort"] == [
            {"sampleTime": {"order": "asc"}},
            {"imagePid": {"order": "asc"}},
            {"modelId": {"order": "asc"}},
        ]

    def test_previous_link(self, api_client, score_documents):
        page_1 = api_client.get("/api/v2/ifcb-species-scores/", {"page_size": 100}).json()
        page_2 = self.follow(api_client, page_1["links"]["next"])
        page_3 = self.follow(api_client, page_2["links"]["next"])

        back_to_2 = self.follow(api_client, page_3["links"]["previous"])
        assert back_to_2["page"] == 2
        assert [r["Id"] for r in back_to_2["results"]] == [r["Id"] for r in page_2["results"]]
        assert back_to_2["links"]["next"] == page_2["links"]["next"]

        back_to_1 = self.follow(api_client, page_2["links"]["previous"])
        assert [r["Id"] for r in back_to_1["results"]] == [r["Id"] for r in page_1["results"]]

    def test_past_the_last_document(self, api_client, score_documents):
        # the reported error: the page after the last Bin has no results
        last = score_documents[-1]["sort"]
        response = api_client.get(
            "/api/v2/ifcb-species-scores/",
            {"search_after": ",".join(str(value) for value in last), "page": 4},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["results"] == []
        assert data["links"] == {"next": None, "previous": None}

    def test_default_page_size(self, api_client, score_documents, fake_opensearch):
        data = api_client.get("/api/v2/ifcb-species-scores/").json()
        assert data["pageSize"] == 1000
        assert fake_opensearch.searches_for(SCORES_INDEX_NAME)[0]["body"]["size"] == 1000
        # all 250 documents fit on the first page
        assert len(data["results"]) == 250
        assert data["links"]["next"] is None

    def test_page_size(self, api_client, score_documents):
        data = api_client.get("/api/v2/ifcb-species-scores/", {"page_size": 30}).json()
        assert len(data["results"]) == 30
        assert "page_size=30" in data["links"]["next"]

    @pytest.mark.parametrize("page_size", ["0", "10001", "abc"])
    def test_invalid_page_size(self, api_client, score_documents, page_size):
        response = api_client.get("/api/v2/ifcb-species-scores/", {"page_size": page_size})
        assert response.status_code == 400

    @pytest.mark.parametrize("cursor", ["1781395157000", "1781395157000,,modelA", "a,b,c,d"])
    def test_invalid_cursor(self, api_client, score_documents, cursor):
        # ex: a timestamp only cursor from before the sort had a tiebreaker
        response = api_client.get("/api/v2/ifcb-species-scores/", {"search_after": cursor, "page": 118})
        assert response.status_code == 400

    def test_bookmark(self, api_client, score_documents, fake_opensearch, target_species):
        bookmark = MapBookmark.objects.create(
            start_date=datetime.datetime(2026, 6, 1, tzinfo=datetime.UTC),
            end_date=datetime.datetime(2026, 7, 31, tzinfo=datetime.UTC),
            species=["Karenia"],
            data_layers=["ifcb_bin_locations_layer"],
            latitude=42.89,
            longitude=-69.75,
            zoom=6.7,
            seasonal=True,
            agreement="strict",
            bbox_sw=[-70.5, 43.5],
            bbox_ne=[-69.5, 44.5],
        )
        data = api_client.get(
            "/api/v2/ifcb-species-scores/", {"bookmark": bookmark.pk, "page_size": 100}
        ).json()

        assert data["bookmark"] == bookmark.pk
        # model agreement doesn't apply to the image records
        assert data["filters"] == {
            "startDate": "2026-06-01",
            "endDate": "2026-07-31",
            "seasonal": "true",
            "excludeMonthRange": "false",
            "species": "Karenia",
            "bboxSw": "-70.5,43.5",
            "bboxNe": "-69.5,44.5",
        }
        query = fake_opensearch.searches_for(SCORES_INDEX_NAME)[0]["body"]["query"]["bool"]
        assert {"terms": {"species": ["Karenia"]}} in query["must"]
        assert "should" in query["must"][0]["bool"]  # seasonal date ranges
        assert query["filter"]["geo_bounding_box"]["point"] == {
            "bottom_left": [-70.5, 43.5],
            "top_right": [-69.5, 44.5],
        }
        # the next page keeps the bookmark
        assert "bookmark=" in data["links"]["next"]
        page_2 = self.follow(api_client, data["links"]["next"])
        assert page_2["bookmark"] == bookmark.pk

    def test_unknown_bookmark(self, api_client, score_documents):
        assert api_client.get("/api/v2/ifcb-species-scores/", {"bookmark": 999}).status_code == 404

    def test_search_error_status(self, api_client, fake_opensearch):
        def fail(body):
            raise RuntimeError("Opensearch is down")

        fake_opensearch.responses[SCORES_INDEX_NAME] = fail
        response = api_client.get("/api/v2/ifcb-species-scores/")
        # an error status so HTTP clients see the failure
        assert response.status_code == 502


class TestBinLocations:
    url = "/api/v2/ifcb-bin-locations/"

    def test_annotated(self, api_client, fake_opensearch):
        fake_opensearch.responses[ANNOTATIONS_INDEX_NAME] = annotated_species_response([("BIN1", "Karenia")])
        result = api_client.get(self.url, dict(DATE_PARAMS, annotated="true"))
        assert result.status_code == 200
        query = fake_opensearch.searches_for(SUMMARY_INDEX_NAME)[0]["body"]["query"]["bool"]
        assert {"terms": {"binPid": ["BIN1"]}} in query["must"]

    def test_not_annotated_by_default(self, api_client, fake_opensearch):
        api_client.get(self.url, DATE_PARAMS)
        assert not fake_opensearch.searches_for(ANNOTATIONS_INDEX_NAME)

    @staticmethod
    def location(tile, lat, lng, bin_count, datasets, start, end):
        # composite aggregation bucket for a location
        return {
            "key": {"tile": tile},
            "doc_count": bin_count,
            "point": {"location": {"lat": lat, "lon": lng}},
            "start": {"value_as_string": start},
            "end": {"value_as_string": end},
            "datasets": {"buckets": [{"key": dataset} for dataset in datasets]},
        }

    def test_response(self, api_client, fake_opensearch):
        fake_opensearch.responses[SUMMARY_INDEX_NAME] = {
            "aggregations": {
                "locations": {
                    "buckets": [
                        self.location("29/1/1", 43.7921140001, -69.9578820001, 120, ["harpswell"], "2026-08-01T00:00:00.000Z", "2026-08-30T00:00:00.000Z"),
                        self.location("29/2/2", 41.5, -70.5, 1, ["mvco"], "2026-08-10T12:00:00.000Z", "2026-08-10T12:00:00.000Z"),
                    ]
                }
            }
        }

        response = api_client.get(self.url, DATE_PARAMS)

        assert response.status_code == 200
        data = response.json()
        assert data["type"] == "FeatureCollection"
        assert data["metadata"] == {"locationCount": 2, "binCount": 121}
        assert data["features"][0] == {
            "type": "Feature",
            "id": "29/1/1",
            "geometry": {"type": "Point", "coordinates": [-69.957882, 43.792114]},
            "properties": {
                "binCount": 120,
                "datasetIds": ["harpswell"],
                "startTime": "2026-08-01T00:00:00.000Z",
                "endTime": "2026-08-30T00:00:00.000Z",
            },
        }

    def test_query(self, api_client, fake_opensearch):
        api_client.get(self.url, dict(DATE_PARAMS, dataset_id="harpswell", species="Karenia"))

        search = fake_opensearch.searches_for(SUMMARY_INDEX_NAME)[0]
        must = search["body"]["query"]["bool"]["must"]
        assert {"range": {"sampleTime": {"gte": "2026-08-01", "lte": "2026-08-31"}}} in must
        assert {"terms": {"datasetId": ["harpswell"]}} in must
        # species is an image level filter, every Bin location is returned
        assert not any("species" in clause.get("terms", {}) for clause in must)
        composite = search["body"]["aggs"]["locations"]["composite"]
        assert composite["sources"] == [{"tile": {"geotile_grid": {"field": "point", "precision": 29}}}]
        # only the fields needed are returned
        assert "aggregations.locations.after_key" in search["kwargs"]["filter_path"]

    def test_pages_through_locations(self, api_client, fake_opensearch, monkeypatch):
        from habhub.ifcb_datasets.api2.views import IfcbBinLocationsViewSet

        monkeypatch.setattr(IfcbBinLocationsViewSet, "locations_page_size", 1)
        pages = [
            {"aggregations": {"locations": {"after_key": {"tile": "29/1/1"}, "buckets": [self.location("29/1/1", 44, -70, 5, ["a"], "t1", "t2")]}}},
            {"aggregations": {"locations": {"after_key": {"tile": "29/2/2"}, "buckets": [self.location("29/2/2", 41, -70, 3, ["b"], "t1", "t2")]}}},
            {"aggregations": {"locations": {"buckets": []}}},
        ]
        fake_opensearch.responses[SUMMARY_INDEX_NAME] = lambda body: pages[len(fake_opensearch.searches) - 1]

        data = api_client.get(self.url, DATE_PARAMS).json()

        assert [feature["id"] for feature in data["features"]] == ["29/1/1", "29/2/2"]
        searches = fake_opensearch.searches_for(SUMMARY_INDEX_NAME)
        assert len(searches) == 3
        assert searches[1]["body"]["aggs"]["locations"]["composite"]["after"] == {"tile": "29/1/1"}
