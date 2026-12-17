import datetime

import pytest
from django.contrib.gis.geos import Point
from django.core.management import call_command

from habhub.core.models import TargetSpecies
from habhub.ecotaxa import sync
from habhub.ecotaxa.models import (
    EcotaxaAcquisition,
    EcotaxaImage,
    EcotaxaObject,
    EcotaxaProject,
    EcotaxaSample,
    EcotaxaTaxon,
)

pytestmark = pytest.mark.django_db

KARENIA_MIKIMOTOI = {
    "id": 31576,
    "name": "Karenia mikimotoi",
    "display_name": "Karenia mikimotoi<Karenia",
    "lineage": ["Karenia mikimotoi", "Karenia", "Kareniaceae", "Biota"],
    "id_lineage": [31576, 18761, 85670, 1],
    "aphia_id": 233024,
    "rank": "Species",
    "type": "P",
    "status": "A",
}
GUINARDIA = {
    "id": 56065,
    "name": "Guinardia delicatula",
    "display_name": "Guinardia delicatula",
    "lineage": ["Guinardia delicatula", "Guinardia", "Biota"],
    "id_lineage": [56065, 56000, 1],
    "aphia_id": 149112,
    "rank": "Species",
    "type": "P",
    "status": "A",
}
SAMPLE_ID = 20740000001
ACQUISITION_ID = 207400000001


def ecotaxa_object(objid, orig_id, taxon_id, lat=47.0, lng=-47.25, imgcount=1, who=2725):
    # an object_set query row with every field the sync asks for
    return {
        "objid": objid,
        "sample_id": SAMPLE_ID,
        "acquisition_id": ACQUISITION_ID,
        "obj.orig_id": orig_id,
        "obj.classif_id": taxon_id,
        "obj.classif_who": who,
        "obj.classif_when": "2026-02-12T00:00:00",
        "obj.classif_score": None,
        "obj.classif_auto_id": 85000,
        "obj.classif_auto_score": 0.87,
        "obj.classif_auto_when": "2026-01-02T03:04:05",
        "obj.classif_crossvalidation_id": None,
        "obj.latitude": lat,
        "obj.longitude": lng,
        "obj.objdate": "2024-11-20",
        "obj.objtime": "16:40:38",
        "obj.depth_min": 1.5,
        "obj.depth_max": 2.0,
        "obj.sunpos": "D",
        "obj.complement_info": None,
        "obj.object_link": "https://habon-ifcb.whoi.edu/image?image=02042&bin=D20241120T164038_IFCB193",
        "obj.imgcount": imgcount,
        "img.imgid": objid * 10,
        "img.file_name": f"134752/{objid}.png",
        "img.orig_file_name": f"{orig_id}.png",
        "img.width": 112,
        "img.height": 76,
        "img.thumb_file_name": None,
        "img.thumb_width": None,
        "img.thumb_height": None,
        "fre.roi_number": 2042.0,
    }


class FakeEcotaxa:
    def __init__(self, objects, taxa=(KARENIA_MIKIMOTOI, GUINARDIA)):
        # objects by status code
        self.objects = objects
        self.taxa = {taxon["id"]: taxon for taxon in taxa}
        self.extra_images = {}
        self.logged_in = False
        self.fail = False
        self.requests = []

    def login(self):
        self.logged_in = True

    def get_project(self, project_id):
        return {
            "projid": project_id,
            "title": "AZMP_subset",
            "instrument": "IFCB",
            "obj_free_cols": {"roi_number": "n01"},
            "sample_free_cols": {"source": "t01"},
            "acquisition_free_cols": {},
            "process_free_cols": {},
        }

    def query_objects(self, project_id, fields, filters, img_order=1):
        if self.fail:
            raise RuntimeError("EcoTaxa is down")
        for row in self.objects.get(filters["statusfilter"], []):
            if img_order == 1:
                yield {key: value for key, value in row.items() if key in fields or key in ("objid", "sample_id", "acquisition_id")}
            elif (row["objid"], img_order) in self.extra_images:
                yield {"objid": row["objid"], **self.extra_images[(row["objid"], img_order)]}

    def get_samples(self, project_id):
        # the search doesn't have the free columns
        return [{"sampleid": SAMPLE_ID, "orig_id": "D20241120T164038_IFCB193", "latitude": 0.0, "longitude": 0.0,
                 "dataportal_descriptor": None, "free_columns": {}}]

    def get_acquisitions(self, project_id):
        return [{"acquisid": ACQUISITION_ID, "acq_sample_id": SAMPLE_ID, "orig_id": "__DUMMY_ID__", "instrument": None,
                 "free_columns": {}}]

    def get(self, path, **params):
        self.requests.append(path)
        assert path == f"/sample/{SAMPLE_ID}"
        return dict(self.get_samples(None)[0], free_columns={"source": "IFCB193"})

    def get_process(self, process_id):
        raise AssertionError("the project has no process free columns")

    def get_user_name(self, user_id):
        return {2725: "Michael Brosnahan"}.get(user_id, "")

    def get_taxa(self, taxon_ids):
        return [self.taxa[taxon_id] for taxon_id in taxon_ids]


@pytest.fixture
def bins(monkeypatch):
    # the IFCB summary index: the Bin's dataset, location and sample time
    found = {
        "D20241120T164038_IFCB193": {
            "dataset_id": "azmp",
            "point": Point(-66.9, 43.6, srid=4326),
            "sample_time": datetime.datetime(2024, 11, 20, 16, 40, 38, tzinfo=datetime.UTC),
        }
    }
    monkeypatch.setattr(sync, "fetch_bins", lambda bin_pids: {pid: found[pid] for pid in bin_pids if pid in found})
    return found


@pytest.fixture
def cache_clears(monkeypatch):
    clears = []
    monkeypatch.setattr(sync, "clear_cache", lambda: clears.append(True))
    return clears


@pytest.fixture
def project(db):
    # added by the ifcb_datasets 0027 migration
    return EcotaxaProject.objects.get(project_id=20740)


def objects_by_status():
    return {
        "P": [ecotaxa_object(3, "D20241120T164038_IFCB193_00003", 56065)],
        "V": [ecotaxa_object(1, "D20241120T164038_IFCB193_02042", 31576)],
        # no EcoTaxa location: uses the Bin's
        "D": [ecotaxa_object(2, "D20241120T164038_IFCB193_00007", 31576, lat=0.0, lng=0.0)],
    }


def test_parse_image_pid():
    assert sync.parse_image_pid("D20241120T164038_IFCB193_05067") == {
        "bin_pid": "D20241120T164038_IFCB193",
        "image_number": 5067,
        "sample_time": datetime.datetime(2024, 11, 20, 16, 40, 38, tzinfo=datetime.UTC),
    }
    assert sync.parse_image_pid("not_an_ifcb_image") is None
    assert sync.parse_image_pid(None) is None


def test_geo_point():
    for value in ([-70.5, 43.25], {"lat": 43.25, "lon": -70.5}, "43.25,-70.5"):
        point = sync.geo_point(value)
        assert (point.x, point.y) == (-70.5, 43.25)
    assert sync.geo_point(None) is None


def test_match_target_species(target_species):
    karenia = next(species for species in target_species if species.species_id == "Karenia")
    assert sync.match_target_species(["Karenia mikimotoi", "Karenia", "Biota"], target_species) == karenia
    assert sync.match_target_species(["Guinardia", "Biota"], target_species) is None


def test_sync(project, target_species, bins, cache_clears):
    client = FakeEcotaxa(objects_by_status())

    assert sync.sync_projects(client=client) == {20740: 3}

    assert client.logged_in
    obj = EcotaxaObject.objects.get(object_id=1)
    assert obj.project == project
    assert obj.orig_id == "D20241120T164038_IFCB193_02042"
    assert obj.status == "validated"
    assert obj.taxon.taxon_id == 31576
    # matched to the TargetSpecies by the category's lineage
    assert obj.target_species.species_id == "Karenia"
    assert obj.classif_who == 2725
    assert obj.classif_who_name == "Michael Brosnahan"
    assert obj.classif_when == datetime.datetime(2026, 2, 12, tzinfo=datetime.UTC)
    assert obj.classif_auto_id == 85000
    assert obj.classif_auto_score == 0.87
    assert obj.classif_auto_when == datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
    assert (obj.latitude, obj.longitude) == (47.0, -47.25)
    assert (obj.point.x, obj.point.y) == (-47.25, 47.0)
    assert obj.objdate == datetime.date(2024, 11, 20)
    assert obj.objtime == datetime.time(16, 40, 38)
    assert obj.sample_time == datetime.datetime(2024, 11, 20, 16, 40, 38, tzinfo=datetime.UTC)
    assert (obj.depth_min, obj.depth_max, obj.sunpos) == (1.5, 2.0, "D")
    assert obj.complement_info == ""
    assert obj.object_link.startswith("https://habon-ifcb.whoi.edu/image")
    assert obj.image_count == 1
    # free columns by name
    assert obj.free_columns == {"roi_number": 2042.0}
    assert (obj.bin_pid, obj.image_number, obj.dataset_id) == ("D20241120T164038_IFCB193", 2042, "azmp")
    assert obj.sample.sample_id == SAMPLE_ID
    assert obj.acquisition.acquisition_id == ACQUISITION_ID

    image = obj.images.get()
    assert (image.rank, image.image_id, image.file_name, image.width, image.height) == (1, 10, "134752/1.png", 112, 76)
    assert image.url == "https://ecotaxa.obs-vlfr.fr/vault/134752/1.png"
    assert image.thumb_url is None

    # 0,0 in EcoTaxa: the Bin's location
    point = EcotaxaObject.objects.get(object_id=2).point
    assert (point.x, point.y) == (-66.9, 43.6)
    assert EcotaxaObject.objects.get(object_id=2).status == "dubious"
    predicted = EcotaxaObject.objects.get(object_id=3)
    assert predicted.status == "predicted"
    assert predicted.target_species is None

    # the sample's free columns come from the sample lookup, not the search
    assert EcotaxaSample.objects.get().free_columns == {"source": "IFCB193"}
    assert EcotaxaAcquisition.objects.get().sample_id == SAMPLE_ID

    taxon = EcotaxaTaxon.objects.get(taxon_id=31576)
    assert (taxon.aphia_id, taxon.rank, taxon.taxon_type, taxon.taxon_status) == (233024, "Species", "P", "A")
    project.refresh_from_db()
    assert project.title == "AZMP_subset"
    assert project.instrument == "IFCB"
    assert project.free_columns["object"] == {"roi_number": "n01"}
    assert project.object_count == 3
    assert project.last_synced is not None
    assert project.last_error == ""
    assert cache_clears == [True]


def test_resync_replaces_project_data(project, target_species, bins, cache_clears):
    client = FakeEcotaxa(objects_by_status())
    sync.sync_projects(client=client)

    # object 2 was deleted in EcoTaxa, object 1 reclassified, object 3 lost an image
    reclassified = ecotaxa_object(1, "D20241120T164038_IFCB193_02042", 56065)
    client.objects = {"V": [reclassified], "P": [dict(ecotaxa_object(3, "D20241120T164038_IFCB193_00003", 56065), **{"img.file_name": None})]}
    sync.sync_projects(client=client)

    assert set(EcotaxaObject.objects.values_list("object_id", flat=True)) == {1, 3}
    obj = EcotaxaObject.objects.get(object_id=1)
    assert obj.taxon.taxon_id == 56065
    assert obj.target_species is None
    assert list(EcotaxaImage.objects.values_list("object_id", flat=True)) == [1]
    project.refresh_from_db()
    assert project.object_count == 2


def test_sync_extra_images(project, target_species, bins, cache_clears):
    client = FakeEcotaxa({"V": [ecotaxa_object(1, "D20241120T164038_IFCB193_02042", 31576, imgcount=2)]})
    client.extra_images[(1, 2)] = {
        "img.imgid": 99, "img.file_name": "134752/1b.png", "img.orig_file_name": "", "img.width": 10,
        "img.height": 20, "img.thumb_file_name": "134752/1b_t.png", "img.thumb_width": 5, "img.thumb_height": 10,
    }

    sync.sync_projects(client=client)

    images = list(EcotaxaImage.objects.order_by("rank"))
    assert [(image.rank, image.file_name) for image in images] == [(1, "134752/1.png"), (2, "134752/1b.png")]
    assert images[1].thumb_url == "https://ecotaxa.obs-vlfr.fr/vault/134752/1b_t.png"


def test_non_ifcb_objects(project, target_species, bins, cache_clears):
    # kept, without the IFCB fields
    client = FakeEcotaxa({"V": [ecotaxa_object(1, "uvp5_station12_0001", 31576)]})

    sync.sync_projects(client=client)

    obj = EcotaxaObject.objects.get()
    assert (obj.bin_pid, obj.image_number, obj.dataset_id) == ("", None, "")
    # objdate/objtime
    assert obj.sample_time == datetime.datetime(2024, 11, 20, 16, 40, 38, tzinfo=datetime.UTC)


def test_dry_run(project, target_species, bins, cache_clears):
    summary = sync.sync_projects(client=FakeEcotaxa(objects_by_status()), dry_run=True)[20740]

    assert summary["objects"] == 3
    assert summary["statuses"] == {"predicted": 1, "validated": 1, "dubious": 1}
    assert summary["species"] == {"(not a TargetSpecies)": 1, "Karenia": 2}
    assert summary["bins_in_habhub"] == 1
    assert summary["with_location"] == 3
    assert summary["ecotaxa_location"] == 2
    assert not EcotaxaObject.objects.exists()
    assert cache_clears == []


def test_failed_sync_keeps_data(project, target_species, bins, cache_clears):
    client = FakeEcotaxa(objects_by_status())
    sync.sync_projects(client=client)
    client.fail = True

    assert sync.sync_projects(client=client) == {20740: None}

    assert EcotaxaObject.objects.count() == 3
    project.refresh_from_db()
    assert project.last_error == "EcoTaxa is down"


def test_sync_keeps_edited_target_species(project, target_species, bins, cache_clears):
    # categories edited in the admin keep their TargetSpecies
    pseudo = TargetSpecies.objects.get(species_id="Pseudo-nitzschia")
    EcotaxaTaxon.objects.create(taxon_id=56065, name="old name", target_species=pseudo)

    sync.sync_projects(client=FakeEcotaxa(objects_by_status()))

    taxon = EcotaxaTaxon.objects.get(taxon_id=56065)
    assert taxon.name == "Guinardia delicatula"
    assert taxon.target_species == pseudo
    assert EcotaxaObject.objects.get(object_id=3).target_species == pseudo


def test_update_object_species(project, target_species, bins, cache_clears):
    sync.sync_projects(client=FakeEcotaxa(objects_by_status()))
    pseudo = TargetSpecies.objects.get(species_id="Pseudo-nitzschia")

    # a parent category's TargetSpecies applies to children without their own
    EcotaxaTaxon.objects.create(taxon_id=56000, name="Guinardia", target_species=pseudo)
    assert sync.update_object_species() == 1

    assert EcotaxaObject.objects.get(object_id=3).target_species == pseudo
    assert EcotaxaObject.objects.get(object_id=1).target_species.species_id == "Karenia"
    assert sync.update_object_species() == 0


def test_inactive_projects_skipped(project, target_species, bins, cache_clears):
    EcotaxaProject.objects.update(active=False)
    client = FakeEcotaxa(objects_by_status())

    assert sync.sync_projects(client=client) == {}
    # one project by ID even if it's inactive
    assert sync.sync_projects(20740, client=client) == {20740: 3}


def test_command(project, target_species, bins, cache_clears, monkeypatch, capsys):
    monkeypatch.setattr(sync, "EcotaxaClient", lambda: FakeEcotaxa(objects_by_status()))
    from habhub.ecotaxa.management.commands import sync_ecotaxa as command

    monkeypatch.setattr(command, "sync_projects", lambda project_id, dry_run: sync.sync_projects(project_id, dry_run=dry_run))

    call_command("sync_ecotaxa", "--project", "12345", "--add", "--dry-run")
    assert EcotaxaProject.objects.filter(project_id=12345).exists()
    output = capsys.readouterr().out
    assert "Project 12345 (dry run, nothing written):" in output
    assert "objects: 3" in output
