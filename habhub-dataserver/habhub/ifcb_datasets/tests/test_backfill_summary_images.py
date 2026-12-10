import datetime

from habhub.ifcb_datasets.management.commands import backfill_summary_images as backfill


def score_hit(bin_pid, label, model, image, score):
    return {
        "fields": {
            "binPid": [bin_pid],
            "species": [label],
            "modelId": [model],
            "imageNumber": [image],
            "score": [score],
        }
    }


def test_build_bin_images_routes_tagged_labels(monkeypatch):
    queries = []

    def scan(client, query, **kwargs):
        queries.append(query)
        return [
            score_hit("BIN1", "Pseudo-nitzschia", "m1", 5, 0.9),
            score_hit("BIN1", "Pseudo-nitzschia_TAG_3cell", "m1", 7, 0.8),
            score_hit("BIN1", "Alexandrium_catenella_TAG_doublet", "m2", 9, 0.7),
            # below the stored score
            score_hit("BIN1", "Pseudo-nitzschia_TAG_2cell", "m1", 8, 0.4),
            # not a TargetSpecies
            score_hit("BIN1", "Karenia_brevis_TAG_stress", "m1", 10, 0.9),
        ]

    monkeypatch.setattr(backfill.helpers, "scan", scan)
    start = datetime.datetime(2025, 1, 1)
    bin_images = backfill.build_bin_images(
        None, start, start + datetime.timedelta(days=31), ["Pseudo-nitzschia", "Alexandrium_catenella", "Karenia"]
    )

    assert bin_images == {
        "BIN1": {
            "i": {"Pseudo-nitzschia": {"m1": [(5, 90)]}},
            "t": {
                "Pseudo-nitzschia": {"m1": [(7, 3, 80)]},
                "Alexandrium_catenella": {"m2": [(9, 2, 70)]},
            },
        }
    }
    assert backfill.build_summary_fields(bin_images["BIN1"]) == {
        "i": {"Pseudo-nitzschia": {"m1": [590]}},
        "t": {
            "Pseudo-nitzschia": {"m1": [70380]},
            "Alexandrium_catenella": {"m2": [90270]},
        },
    }
    # the species and their tagged labels are read
    labels = queries[0]["query"]["bool"]["must"][1]["bool"]["should"]
    assert {"prefix": {"species": "Pseudo-nitzschia_TAG_"}} in labels
    assert {"terms": {"species": ["Pseudo-nitzschia", "Alexandrium_catenella", "Karenia"]}} in labels


def test_tags_only_reads_only_tagged_labels():
    query = backfill.species_labels_query(["Pseudo-nitzschia"], tags_only=True)
    assert query["bool"]["should"] == [{"prefix": {"species": "Pseudo-nitzschia_TAG_"}}]
