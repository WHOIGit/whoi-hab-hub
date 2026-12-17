import datetime

import pytest
from django.contrib.gis.geos import Point
from django.utils import timezone

from habhub.core.models import TargetSpecies
from habhub.ecotaxa.models import (
    EcotaxaAcquisition,
    EcotaxaImage,
    EcotaxaObject,
    EcotaxaProject,
    EcotaxaSample,
    EcotaxaTaxon,
)
from habhub.ifcb_datasets.tests.conftest import api_client, fake_opensearch, target_species  # noqa: F401


@pytest.fixture
def project(db):
    # added by the ifcb_datasets 0027 migration
    project = EcotaxaProject.objects.get(project_id=20740)
    project.free_columns = {"object": {"roi_number": "n01"}, "sample": {"source": "t01"}, "acquisition": {}, "process": {}}
    project.instrument = "IFCB"
    project.save()
    return project


@pytest.fixture
def taxa(target_species):
    karenia = TargetSpecies.objects.get(species_id="Karenia")
    return {
        "karenia": EcotaxaTaxon.objects.create(
            taxon_id=18761, name="Karenia", display_name="Karenia",
            lineage=["Karenia", "Biota"], id_lineage=[18761, 1], target_species=karenia,
        ),
        "mikimotoi": EcotaxaTaxon.objects.create(
            taxon_id=31576, name="Karenia mikimotoi", display_name="Karenia mikimotoi<Karenia",
            lineage=["Karenia mikimotoi", "Karenia", "Biota"], id_lineage=[31576, 18761, 1],
            aphia_id=233024, rank="Species", target_species=karenia,
        ),
        "cryptophyta": EcotaxaTaxon.objects.create(
            taxon_id=376, name="Cryptophyta", display_name="Cryptophyta",
            lineage=["Cryptophyta", "Biota"], id_lineage=[376, 1],
        ),
    }


@pytest.fixture
def make_object(project):
    """Create an EcoTaxa object, with a sample for its Bin and one image."""
    def make(object_id, taxon, lng=-70.1, lat=43.9, when="2024-08-10T12:00:00", status="validated", **fields):
        sample_time = datetime.datetime.fromisoformat(when).replace(tzinfo=datetime.UTC)
        bin_pid = fields.pop("bin_pid", f"D{sample_time:%Y%m%dT%H%M%S}_IFCB110")
        sample, _ = EcotaxaSample.objects.get_or_create(
            sample_id=fields.pop("sample_id", abs(hash(bin_pid)) % 10**9),
            defaults={"project": project, "orig_id": bin_pid, "free_columns": {"source": "IFCB110"}},
        )
        acquisition, _ = EcotaxaAcquisition.objects.get_or_create(
            acquisition_id=sample.sample_id + 1,
            defaults={"project": project, "sample": sample, "orig_id": "__DUMMY__", "free_columns": {}},
        )
        obj = EcotaxaObject.objects.create(
            object_id=object_id,
            project=project,
            sample=sample,
            acquisition=acquisition,
            orig_id=f"{bin_pid}_{object_id % 100000:05}",
            taxon=taxon,
            target_species=taxon.target_species if taxon else None,
            status=status,
            latitude=lat,
            longitude=lng,
            point=Point(lng, lat, srid=4326) if lat is not None else None,
            sample_time=sample_time,
            objdate=sample_time.date(),
            objtime=sample_time.time(),
            image_count=1,
            free_columns={"roi_number": object_id % 100000},
            bin_pid=bin_pid,
            image_number=object_id % 100000,
            dataset_id=fields.pop("dataset_id", "harpswell"),
            synced_at=timezone.now(),
            **fields,
        )
        EcotaxaImage.objects.create(object=obj, rank=1, file_name=f"1347/{object_id}.png", width=100, height=50)
        return obj

    return make
