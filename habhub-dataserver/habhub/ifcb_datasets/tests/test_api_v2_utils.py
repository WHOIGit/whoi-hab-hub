import datetime

import pytest
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from rest_framework.exceptions import ValidationError

from habhub.ifcb_datasets.api2.mixins import (
    ScoresFiltersMixin,
    get_bounding_box,
    get_seasonal_ranges,
)
from habhub.ifcb_datasets.api2.views import (
    IfcbBinViewSet,
    IfcbSpatialGridViewSet,
    decode_geohash_center,
    encode_geohash,
    snap_to_grid,
)
from habhub.ifcb_datasets.opensearch import (
    build_histogram_fields,
    build_tag_fields,
    label_cells,
    label_species,
)


class TestGeohash:
    def test_encode_matches_postgis(self):
        # PostGIS ST_GeoHash() values, the v1 spatial grid square IDs
        assert encode_geohash(44.0, -70.0) == "dry4r"
        assert encode_geohash(0.0, 0.0) == "s0000"
        assert encode_geohash(-90.0, -180.0) == "00000"

    def test_decode_center_snaps_back_to_grid_point(self):
        lat, lng = decode_geohash_center("dry4r")
        assert snap_to_grid(lng, 0.5) == -70.0
        assert snap_to_grid(lat, 0.5) == 44.0

    def test_decode_invalid(self):
        # "a", "i", "l" and "o" aren't geohash characters
        assert decode_geohash_center("abcde") is None


class TestSnapToGrid:
    def test_rounds_half_to_even(self):
        # same as PostGIS ST_SnapToGrid()
        assert snap_to_grid(0.25, 0.5) == 0.0
        assert snap_to_grid(0.75, 0.5) == 1.0
        assert snap_to_grid(-70.1, 0.5) == -70.0
        assert snap_to_grid(-69.8, 0.5) == -70.0


class TestHistogramFields:
    def test_encodes_bucket_and_count(self):
        species_scores = {"Karenia": {"modelA": [[42, 1], [99, 12]], "modelB": [[50, 3]]}}

        assert build_histogram_fields(species_scores) == {
            "Karenia": {"modelA": [42000001, 99000012], "modelB": [50000003]}
        }


class TestTaggedLabels:
    @pytest.mark.parametrize(
        "label, species, cells",
        [
            ("Pseudo-nitzschia", "Pseudo-nitzschia", 1),
            ("Pseudo-nitzschia_TAG_3cell", "Pseudo-nitzschia", 3),
            ("Pseudo-nitzschia_TAG_external_parasite", "Pseudo-nitzschia", 1),
            ("Alexandrium_catenella_TAG_2cell_TAG_chain", "Alexandrium_catenella", 2),
            ("Alexandrium_catenella_TAG_4cell_TAG_chain", "Alexandrium_catenella", 4),
            ("Alexandrium_catenella_TAG_doublet", "Alexandrium_catenella", 2),
            ("Alexandrium_catenella_TAG_chain", "Alexandrium_catenella", 1),
            ("Margalefidinium_TAG_doublet", "Margalefidinium", 2),
            ("Karenia_TAG_stress", "Karenia", 1),
            # the name before the tags, not the genus
            ("Karenia_brevis_TAG_stress", "Karenia_brevis", 1),
            # capped so the cells fit in the encoded value
            ("Pseudo-nitzschia_TAG_250cell", "Pseudo-nitzschia", 99),
        ],
    )
    def test_species_and_cells(self, label, species, cells):
        assert label_species(label) == species
        assert label_cells(label) == cells

    def test_encodes_image_cells_and_bucket(self):
        tag_images = {"Pseudo-nitzschia": {"modelA": [(1234, 3, 87), (12, 2, 50)]}}

        assert build_tag_fields(tag_images) == {
            # (imageNumber * 100 + cells) * 100 + bucket, sorted by image
            "Pseudo-nitzschia": {"modelA": [120250, 12340387]}
        }


def filters_for(view_class, params=None):
    # run ScoresFiltersMixin.handle_query_param_filters() for a request
    view = view_class()
    view.request = Request(APIRequestFactory().get("/", params or {}))
    return view.handle_query_param_filters()


def sample_time_range(query):
    return next(
        clause["range"]["sampleTime"]
        for clause in query["query"]["bool"]["must"]
        if "sampleTime" in clause.get("range", {})
    )


class TestScoresFilters:
    def test_date_params(self):
        query = filters_for(
            ScoresFiltersMixin, {"start_date": "2026-08-01", "end_date": "2026-08-31"}
        )
        assert sample_time_range(query) == {"gte": "2026-08-01", "lte": "2026-08-31"}

    @pytest.mark.parametrize(
        "view_class, days",
        [(ScoresFiltersMixin, 365), (IfcbSpatialGridViewSet, 365), (IfcbBinViewSet, 31)],
    )
    def test_default_date_range(self, view_class, days):
        # the bins list defaults to the past month, the other views to the past year
        start = datetime.datetime.fromisoformat(sample_time_range(filters_for(view_class))["gte"])
        assert abs((timezone.now() - start) - datetime.timedelta(days=days)) < datetime.timedelta(days=2)

    def test_seasonal_filter(self):
        # June-July of every year from 2020 to 2026, inside the full date range
        query = filters_for(
            ScoresFiltersMixin,
            {"start_date": "2020-06-01", "end_date": "2026-07-31", "seasonal": "true"},
        )
        date_query = query["query"]["bool"]["must"][0]["bool"]
        assert date_query["filter"] == [
            {"range": {"sampleTime": {"gte": "2020-06-01", "lte": "2026-07-31"}}}
        ]
        assert date_query["minimum_should_match"] == 1
        seasons = [clause["range"]["sampleTime"] for clause in date_query["should"]]
        assert {"gte": "2020-06-01", "lte": "2020-07-31"} in seasons
        assert {"gte": "2026-06-01", "lte": "2026-07-31"} in seasons

    def test_not_seasonal_without_dates(self):
        query = filters_for(ScoresFiltersMixin, {"seasonal": "true"})
        assert "range" in query["query"]["bool"]["must"][0]

    @pytest.mark.parametrize(
        "start, end, exclude, expected",
        [
            # May-June of each year
            ("2024-05-01", "2025-06-30", False,
             [("2023-05-01", "2023-06-30"), ("2024-05-01", "2024-06-30"), ("2025-05-01", "2025-06-30")]),
            # exclude_month_range: July-April, spanning the new year
            ("2024-05-01", "2025-06-30", True,
             [("2023-06-30", "2024-05-01"), ("2024-06-30", "2025-05-01"), ("2025-06-30", "2026-05-01")]),
            # a season spanning the new year: Nov-Feb
            ("2024-11-01", "2025-02-28", False,
             [("2023-11-01", "2024-02-28"), ("2024-11-01", "2025-02-28"), ("2025-11-01", "2026-02-28")]),
            # Feb 29 becomes Feb 28 in other years
            ("2023-02-01", "2024-02-29", False,
             [("2022-02-01", "2022-02-28"), ("2023-02-01", "2023-02-28"), ("2024-02-01", "2024-02-29")]),
        ],
    )
    def test_seasonal_ranges(self, start, end, exclude, expected):
        ranges = get_seasonal_ranges(
            datetime.date.fromisoformat(start), datetime.date.fromisoformat(end), exclude
        )
        assert ranges == [{"gte": gte, "lte": lte} for gte, lte in expected]

    def test_bbox_is_not_rounded(self):
        query = filters_for(
            ScoresFiltersMixin, {"bbox_sw": "-70.123456,43.987654", "bbox_ne": "-69.5,44.25"}
        )
        assert query["query"]["bool"]["filter"]["geo_bounding_box"]["point"] == {
            "bottom_left": [-70.123456, 43.987654],
            "top_right": [-69.5, 44.25],
        }

    def test_invalid_bbox(self):
        with pytest.raises(ValidationError):
            filters_for(ScoresFiltersMixin, {"bbox_sw": "abc", "bbox_ne": "-69,44"})

    @pytest.mark.parametrize(
        "sw, ne, expected",
        [
            ("-71,41", "-69,43", {"bottom_left": [-71, 41], "top_right": [-69, 43]}),
            # MapLibre bounds past 180 after scrolling around the world
            ("-431,41", "-429,43", {"bottom_left": [-71, 41], "top_right": [-69, 43]}),
            # crossing the 180 degree meridian, ex: the Aleutians. West > east
            ("170,50", "190,56", {"bottom_left": [170, 50], "top_right": [-170, 56]}),
            ("170,50", "180,56", {"bottom_left": [170, 50], "top_right": [180, 56]}),
            # zoomed out past the whole world width, only filter by latitude
            ("-300,-60", "200,70", {"bottom_left": [-180, -60], "top_right": [180, 70]}),
            ("-300,-90", "200,90", None),
        ],
    )
    def test_bounding_box(self, sw, ne, expected):
        assert get_bounding_box(sw, ne) == expected

    @pytest.mark.parametrize(
        "sw, ne",
        [("-71,95", "-69,96"), ("-71,43", "-69,41"), ("-71", "-69,43"), ("a,b", "-69,43")],
    )
    def test_bounding_box_errors(self, sw, ne):
        with pytest.raises(ValidationError):
            get_bounding_box(sw, ne)

    def test_dataset_species_and_bbox_filters(self):
        query = filters_for(
            ScoresFiltersMixin,
            {
                "dataset_id": "harpswell,mvco",
                "species": "Karenia",
                "bbox_sw": "-71,41",
                "bbox_ne": "-69,43",
            },
        )
        must = query["query"]["bool"]["must"]
        assert {"terms": {"datasetId": ["harpswell", "mvco"]}} in must
        assert {"terms": {"species": ["Karenia"]}} in must
        assert query["query"]["bool"]["filter"] == {
            "geo_bounding_box": {
                "point": {"bottom_left": [-71.0, 41.0], "top_right": [-69.0, 43.0]}
            }
        }
