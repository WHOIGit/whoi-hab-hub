import pytest

from habhub.ifcb_datasets import ecotaxa
from habhub.ifcb_datasets.models import EcotaxaProject, EcotaxaTaxon
from habhub.ifcb_datasets.opensearch import ANNOTATIONS_INDEX_NAME, SUMMARY_INDEX_NAME

pytestmark = pytest.mark.django_db

KARENIA_MIKIMOTOI = {
    "id": 31576,
    "name": "Karenia mikimotoi",
    "display_name": "Karenia mikimotoi<Karenia",
    "lineage": ["Karenia mikimotoi", "Karenia", "Kareniaceae", "Biota"],
    "id_lineage": [31576, 18761, 85670, 1],
}
GUINARDIA = {
    "id": 56065,
    "name": "Guinardia delicatula",
    "display_name": "Guinardia delicatula",
    "lineage": ["Guinardia delicatula", "Guinardia", "Biota"],
    "id_lineage": [56065, 56000, 1],
}


def ecotaxa_object(objid, orig_id, taxon_id, when="2026-02-12T00:00:00"):
    return {
        "objid": objid,
        "obj.orig_id": orig_id,
        "obj.latitude": 47.0,
        "obj.longitude": -47.25,
        "obj.classif_id": taxon_id,
        "obj.classif_when": when,
    }


class FakeEcotaxa:
    def __init__(self, objects, taxa):
        # objects by status code
        self.objects = objects
        self.taxa = {taxon["id"]: taxon for taxon in taxa}
        self.logged_in = False
        self.taxa_requests = []

    def login(self):
        self.logged_in = True

    def get_project(self, project_id):
        return {"projid": project_id, "title": "AZMP_subset"}

    def query_objects(self, project_id, fields, filters):
        yield from self.objects.get(filters["statusfilter"], [])

    def get_taxa(self, taxon_ids):
        self.taxa_requests.append(set(taxon_ids))
        return [self.taxa[taxon_id] for taxon_id in taxon_ids]


class FakeIndices:
    def __init__(self):
        self.created = []

    def exists(self, index):
        return index in self.created

    def create(self, index, body, ignore=None):
        self.created.append(index)

    def put_mapping(self, index, body):
        pass


class FakeOpenSearch:
    def __init__(self, bin_datasets):
        self.indices = FakeIndices()
        self.bin_datasets = bin_datasets
        self.deletes = []

    def search(self, index, body, **kwargs):
        assert index == SUMMARY_INDEX_NAME
        pids = body["query"]["terms"]["binPid"]
        return {
            "hits": {
                "hits": [
                    {"_source": {"binPid": pid, "datasetId": self.bin_datasets[pid]}}
                    for pid in pids
                    if pid in self.bin_datasets
                ]
            }
        }

    def delete_by_query(self, index, body, **kwargs):
        self.deletes.append({"index": index, "body": body})


@pytest.fixture
def written(monkeypatch):
    documents = []

    def bulk(client, actions, **kwargs):
        documents.extend(actions)

    monkeypatch.setattr(ecotaxa.helpers, "bulk", bulk)
    return documents


@pytest.fixture
def cache_clears(monkeypatch):
    clears = []
    monkeypatch.setattr(ecotaxa, "clear_v2_annotation_cache", lambda: clears.append(True))
    return clears


@pytest.fixture
def project(db):
    # added by the migration
    return EcotaxaProject.objects.get(project_id=20740)


def test_parse_image_pid():
    assert ecotaxa.parse_image_pid("D20241120T164038_IFCB193_05067") == {
        "binPid": "D20241120T164038_IFCB193",
        "imageNumber": 5067,
        "sampleTime": "2024-11-20T16:40:38Z",
    }
    assert ecotaxa.parse_image_pid("not_an_ifcb_image") is None
    assert ecotaxa.parse_image_pid(None) is None


def test_match_target_species(target_species):
    karenia = next(species for species in target_species if species.species_id == "Karenia")
    # the nearest name in the lineage, the species is under the "Karenia" genus
    assert ecotaxa.match_target_species(KARENIA_MIKIMOTOI["lineage"], target_species) == karenia
    assert ecotaxa.match_target_species(GUINARDIA["lineage"], target_species) is None


def test_sync(project, target_species, written, cache_clears):
    client = FakeEcotaxa(
        {
            "V": [
                ecotaxa_object(1, "D20241120T164038_IFCB193_05063", 31576),
                ecotaxa_object(2, "D20241120T164038_IFCB193_05067", 56065),
                # not an IFCB image
                ecotaxa_object(3, "some_other_object", 56065),
            ],
            "D": [ecotaxa_object(4, "D20241121T000000_IFCB193_00001", 31576)],
        },
        [KARENIA_MIKIMOTOI, GUINARDIA],
    )
    os_client = FakeOpenSearch({"D20241120T164038_IFCB193": "azmp"})

    assert ecotaxa.sync_projects(client=client, os_client=os_client) == {20740: 3}

    assert client.logged_in
    assert ANNOTATIONS_INDEX_NAME in os_client.indices.created
    documents = {document["_id"]: document["_source"] for document in written}
    assert set(documents) == {"20740_1", "20740_2", "20740_4"}
    karenia = documents["20740_1"]
    assert karenia["imagePid"] == "D20241120T164038_IFCB193_05063"
    assert karenia["binPid"] == "D20241120T164038_IFCB193"
    assert karenia["imageNumber"] == 5063
    assert karenia["sampleTime"] == "2024-11-20T16:40:38Z"
    assert karenia["datasetId"] == "azmp"
    assert karenia["point"] == {"lat": 47.0, "lon": -47.25}
    assert karenia["status"] == "validated"
    # Karenia mikimotoi counts as the Karenia TargetSpecies
    assert karenia["species"] == "Karenia"
    assert karenia["taxonName"] == "Karenia mikimotoi<Karenia"
    assert karenia["objectId"] == 1
    # not a TargetSpecies
    assert documents["20740_2"]["species"] is None
    assert documents["20740_4"]["status"] == "dubious"
    # Bins that aren't in HABhub don't have a dataset
    assert documents["20740_4"]["datasetId"] is None

    # the objects that weren't in this sync are removed
    (delete,) = os_client.deletes
    filters = delete["body"]["query"]["bool"]["filter"]
    assert filters[0] == {"term": {"projectId": 20740}}
    assert filters[1]["range"]["syncedAt"]["lt"] == karenia["syncedAt"]

    project.refresh_from_db()
    assert project.title == "AZMP_subset"
    assert project.annotation_count == 3
    assert project.skipped_count == 1
    assert project.last_synced is not None
    assert project.last_error == ""

    # the categories are saved with the matched species
    assert EcotaxaTaxon.objects.get(taxon_id=31576).target_species.species_id == "Karenia"
    assert EcotaxaTaxon.objects.get(taxon_id=56065).target_species is None
    # the cached API responses with annotations are cleared
    assert cache_clears == [True]


def test_sync_keeps_category_changes(project, target_species, written, cache_clears):
    # a category added by hand for the Guinardia genus maps its children
    pseudo_nitzschia = next(species for species in target_species if species.species_id == "Pseudo-nitzschia")
    EcotaxaTaxon.objects.create(taxon_id=56000, name="Guinardia", target_species=pseudo_nitzschia)
    # and a category changed in the admin isn't matched again
    EcotaxaTaxon.objects.create(
        taxon_id=31576, name="Karenia mikimotoi", id_lineage=KARENIA_MIKIMOTOI["id_lineage"], target_species=None
    )
    client = FakeEcotaxa(
        {
            "V": [
                ecotaxa_object(1, "D20241120T164038_IFCB193_05063", 31576),
                ecotaxa_object(2, "D20241120T164038_IFCB193_05067", 56065),
            ]
        },
        [KARENIA_MIKIMOTOI, GUINARDIA],
    )

    ecotaxa.sync_projects(client=client, os_client=FakeOpenSearch({}))

    documents = {document["_id"]: document["_source"] for document in written}
    # 31576 is unmapped, but its "Karenia" parent isn't a saved category
    assert documents["20740_1"]["species"] is None
    assert documents["20740_2"]["species"] == "Pseudo-nitzschia"
    # only the new category is requested from EcoTaxa
    assert client.taxa_requests == [{56065}]


def test_failed_sync_keeps_old_annotations(project, written, cache_clears):
    class FailingEcotaxa(FakeEcotaxa):
        def query_objects(self, *args):
            raise RuntimeError("EcoTaxa is down")

    os_client = FakeOpenSearch({})
    assert ecotaxa.sync_projects(client=FailingEcotaxa({}, []), os_client=os_client) == {20740: None}

    assert not os_client.deletes
    assert not cache_clears
    project.refresh_from_db()
    assert project.last_error == "EcoTaxa is down"


def test_inactive_projects_are_skipped(project, written, cache_clears):
    EcotaxaProject.objects.update(active=False)
    assert ecotaxa.sync_projects(client=FakeEcotaxa({}, []), os_client=FakeOpenSearch({})) == {}


def test_dry_run(project, target_species, written, cache_clears):
    client = FakeEcotaxa(
        {
            "V": [ecotaxa_object(1, "D20241120T164038_IFCB193_05063", 31576)],
            "D": [ecotaxa_object(2, "D20241121T000000_IFCB193_00001", 56065)],
        },
        [KARENIA_MIKIMOTOI, GUINARDIA],
    )
    os_client = FakeOpenSearch({"D20241120T164038_IFCB193": "azmp"})

    (summary,) = ecotaxa.sync_projects(client=client, os_client=os_client, dry_run=True).values()

    assert summary == {
        "annotations": 2,
        "statuses": {"validated": 1, "dubious": 1},
        "species": {"Karenia": 1, "(not a TargetSpecies)": 1},
        "bins": 2,
        "bins_in_habhub": 1,
        "datasets": {"azmp": 1, None: 1},
        "skipped": 0,
    }
    # nothing is written
    assert not written
    assert not os_client.indices.created
    assert not os_client.deletes
    assert not cache_clears
    project.refresh_from_db()
    assert project.last_synced is None


def test_clear_v2_annotation_cache(monkeypatch):
    from habhub.ifcb_datasets.api import cache_utils

    patterns = []
    monkeypatch.setattr(cache_utils.cache, "delete_pattern", patterns.append, raising=False)
    cache_utils.clear_v2_annotation_cache()
    assert patterns == [
        "*/api/v2/ifcb-spatial-grid/*",
        "*/api/v2/ifcb-bins/*",
        "*/api/v2/ifcb-bin-locations/*",
    ]
