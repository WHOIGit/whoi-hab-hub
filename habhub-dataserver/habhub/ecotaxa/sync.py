"""
Sync the classified objects of the active EcoTaxa projects to the HABhub database,
with every EcoTaxa field: the objects and their images, samples, acquisitions,
processes and categories.

Each sync fetches all the predicted, validated and dubious objects of a project and
replaces the project's data in one transaction, so reclassified, reverted or deleted
objects are updated too. Objects without a classification aren't synced.

IFCB objects (orig_id like D20241120T164038_IFCB193_05067) get their Bin pid and image
number, and the Bin's dataset, location and sample time from the IFCB summary index in
Opensearch when EcoTaxa doesn't have them.

EcoTaxa API docs: https://ecotaxa.obs-vlfr.fr/api/docs
"""
import datetime
import logging
import re
from collections import Counter

import requests
from django.conf import settings
from django.contrib.gis.geos import Point
from django.db import transaction
from django.utils import timezone

from habhub.core.models import TargetSpecies
from .models import (
    STATUS_CODES,
    EcotaxaAcquisition,
    EcotaxaImage,
    EcotaxaObject,
    EcotaxaProject,
    EcotaxaSample,
    EcotaxaTaxon,
)

logger = logging.getLogger(__name__)

# "obj." fields of the object_set query, with the model field they're copied to
OBJECT_FIELDS = {
    "obj.orig_id": "orig_id",
    "obj.classif_id": "classif_id",
    "obj.classif_who": "classif_who",
    "obj.classif_when": "classif_when",
    "obj.classif_score": "classif_score",
    "obj.classif_auto_id": "classif_auto_id",
    "obj.classif_auto_score": "classif_auto_score",
    "obj.classif_auto_when": "classif_auto_when",
    "obj.classif_crossvalidation_id": "classif_crossvalidation_id",
    "obj.latitude": "latitude",
    "obj.longitude": "longitude",
    "obj.objdate": "objdate",
    "obj.objtime": "objtime",
    "obj.depth_min": "depth_min",
    "obj.depth_max": "depth_max",
    "obj.sunpos": "sunpos",
    "obj.complement_info": "complement_info",
    "obj.object_link": "object_link",
    "obj.imgcount": "image_count",
}
# "img." fields of the object's image with the rank of the query's img_order
IMAGE_FIELDS = {
    "img.imgid": "image_id",
    "img.file_name": "file_name",
    "img.orig_file_name": "orig_file_name",
    "img.width": "width",
    "img.height": "height",
    "img.thumb_file_name": "thumb_file_name",
    "img.thumb_width": "thumb_width",
    "img.thumb_height": "thumb_height",
}
# IFCB image pid, ex: D20241120T164038_IFCB193_05067
IMAGE_PID_RE = re.compile(r"^(D(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})_IFCB\d+)_(\d+)$")


class EcotaxaClient:
    page_size = 10000
    timeout = 120

    def __init__(self, username=None, password=None, base_url=None):
        self.base_url = base_url or settings.ECOTAXA_API_URL
        self.username = username or settings.ECOTAXA_USERNAME
        self.password = password or settings.ECOTAXA_PASSWORD
        self.session = requests.Session()

    def login(self):
        if not self.username or not self.password:
            raise ValueError("Set ECOTAXA_USERNAME and ECOTAXA_PASSWORD in the environment")
        response = self.session.post(
            f"{self.base_url}/login",
            json={"username": self.username, "password": self.password},
            timeout=self.timeout,
        )
        response.raise_for_status()
        self.session.headers["Authorization"] = f"Bearer {response.json()}"

    def get(self, path, **params):
        response = self.session.get(f"{self.base_url}{path}", params=params, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def get_project(self, project_id):
        return self.get(f"/projects/{project_id}")

    def query_objects(self, project_id, fields, filters, img_order=1):
        """
        Yield {"objid", "sample_id", "acquisition_id", field: value} for each object
        matching the filters.
        """
        window_start = 0
        while True:
            response = self.session.post(
                f"{self.base_url}/object_set/{project_id}/query",
                params={
                    # objid is unique, so pages don't overlap or skip objects
                    "order_field": "obj.objid",
                    "window_start": window_start,
                    "window_size": self.page_size,
                    "img_order": img_order,
                },
                # in the body, the field list can be too long for the URL
                json={**filters, "fields": ",".join(fields)},
                timeout=self.timeout,
            )
            response.raise_for_status()
            data = response.json()
            for index, object_id in enumerate(data["object_ids"]):
                yield {
                    "objid": object_id,
                    "sample_id": data["sample_ids"][index],
                    "acquisition_id": data["acquisition_ids"][index],
                    **dict(zip(fields, data["details"][index])),
                }
            window_start += len(data["object_ids"])
            if not data["object_ids"] or window_start >= data["total_ids"]:
                return

    def get_samples(self, project_id):
        return self.get("/samples/search", project_ids=str(project_id), id_pattern="*")

    def get_acquisitions(self, project_id):
        return self.get("/acquisitions/search", project_id=project_id)

    def get_process(self, process_id):
        return self.get(f"/process/{process_id}")

    def get_user_name(self, user_id):
        # only the name, HABhub doesn't need the annotators' emails
        try:
            return self.get(f"/users/{user_id}").get("name") or ""
        except requests.RequestException:
            logger.warning("No EcoTaxa user %s", user_id)
            return ""

    def get_taxa(self, taxon_ids):
        """EcoTaxa categories with their lineage, by ID."""
        taxa = []
        taxon_ids = sorted(taxon_ids)
        for start in range(0, len(taxon_ids), 100):
            taxa.extend(
                self.get("/taxon_set/query", ids=",".join(str(taxon_id) for taxon_id in taxon_ids[start:start + 100]))
            )
        return taxa


def parse_image_pid(orig_id):
    """The bin pid, image number and sample time of an IFCB image pid, or None."""
    match = IMAGE_PID_RE.match(orig_id or "")
    if not match:
        return None
    bin_pid, year, month, day, hour, minute, second, image_number = match.groups()
    return {
        "bin_pid": bin_pid,
        "image_number": int(image_number),
        "sample_time": datetime.datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(second), tzinfo=datetime.UTC
        ),
    }


def parse_datetime(value):
    # EcoTaxa times are UTC without a timezone
    if not value:
        return None
    parsed = datetime.datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


def parse_date(value):
    return datetime.date.fromisoformat(value) if value else None


def parse_time(value):
    return datetime.time.fromisoformat(value) if value else None


def has_location(latitude, longitude):
    # EcoTaxa uses 0,0 for objects without a location
    return latitude is not None and longitude is not None and (latitude, longitude) != (0, 0)


def fetch_bins(bin_pids):
    """
    {bin pid: {"dataset_id", "point", "sample_time"}} for the Bins in the IFCB summary
    index. Empty if Opensearch can't be reached, the objects keep EcoTaxa's values.
    """
    from habhub.ifcb_datasets.api2.views import connect_opensearch
    from habhub.ifcb_datasets.opensearch import SUMMARY_INDEX_NAME

    bins = {}
    bin_pids = sorted(bin_pids)
    try:
        os_client = connect_opensearch()
        for start in range(0, len(bin_pids), 1000):
            chunk = bin_pids[start:start + 1000]
            response = os_client.search(
                index=SUMMARY_INDEX_NAME,
                body={
                    "size": len(chunk),
                    "_source": ["binPid", "datasetId", "point", "sampleTime"],
                    "query": {"terms": {"binPid": chunk}},
                },
                request_timeout=60,
            )
            for hit in response["hits"]["hits"]:
                source = hit["_source"]
                bins[source["binPid"]] = {
                    "dataset_id": source.get("datasetId") or "",
                    "point": geo_point(source.get("point")),
                    "sample_time": parse_datetime(source.get("sampleTime")),
                }
    except Exception:
        logger.exception("Couldn't look up the EcoTaxa objects' Bins in Opensearch")
    return bins


def geo_point(value):
    # an Opensearch geo_point: [lon, lat], {"lat", "lon"} or "lat,lon"
    if not value:
        return None
    if isinstance(value, dict):
        lon, lat = value["lon"], value["lat"]
    elif isinstance(value, str):
        lat, lon = (float(part) for part in value.split(","))
    else:
        lon, lat = value[:2]
    return Point(float(lon), float(lat), srid=4326)


def match_target_species(lineage, target_species):
    """The TargetSpecies matching the nearest name in a category's lineage."""
    names = {}
    for species in target_species:
        names.setdefault(species.display_name.lower(), species)
        names.setdefault(species.species_id.replace("_", " ").lower(), species)
    for name in lineage:
        if name.lower() in names:
            return names[name.lower()]
    return None


def update_taxa(client, taxon_ids):
    """
    Add the EcoTaxa categories that aren't in the database yet, matched to a
    TargetSpecies by name, and update the EcoTaxa details of the others. The
    TargetSpecies of existing categories aren't changed, they can be edited in the admin.
    """
    if not taxon_ids:
        return
    existing = {taxon.taxon_id: taxon for taxon in EcotaxaTaxon.objects.filter(taxon_id__in=taxon_ids)}
    target_species = list(TargetSpecies.objects.all())
    for data in client.get_taxa(taxon_ids):
        lineage = data.get("lineage") or [data["name"]]
        fields = {
            "name": data["name"],
            "display_name": data.get("display_name") or data["name"],
            "lineage": lineage,
            "id_lineage": data.get("id_lineage") or [data["id"]],
            "aphia_id": data.get("aphia_id"),
            "rank": data.get("rank") or "",
            "taxon_type": data.get("type") or "",
            "taxon_status": data.get("status") or "",
        }
        taxon = existing.get(data["id"])
        if taxon is None:
            EcotaxaTaxon.objects.create(
                taxon_id=data["id"], target_species=match_target_species(lineage, target_species), **fields
            )
        elif any(getattr(taxon, key) != value for key, value in fields.items()):
            for key, value in fields.items():
                setattr(taxon, key, value)
            taxon.save()


def taxa_species():
    """
    {taxon_id: TargetSpecies id} for every category. A category without a
    TargetSpecies uses its nearest parent category's.
    """
    taxa = list(EcotaxaTaxon.objects.values_list("taxon_id", "id_lineage", "target_species_id"))
    mapped = {taxon_id: species_id for taxon_id, _, species_id in taxa if species_id}
    return {
        taxon_id: next(
            (mapped[parent_id] for parent_id in (id_lineage or [taxon_id]) if parent_id in mapped),
            None,
        )
        for taxon_id, id_lineage, _ in taxa
    }


def update_object_species():
    """Set each object's TargetSpecies from its category. Returns the number changed."""
    species = taxa_species()
    changed = 0
    taxa = EcotaxaObject.objects.order_by().values_list("taxon__taxon_id", "target_species_id").distinct()
    for taxon_id, current in taxa:
        if taxon_id is None:
            continue
        new = species.get(taxon_id)
        if new != current:
            changed += EcotaxaObject.objects.filter(taxon__taxon_id=taxon_id).update(target_species_id=new)
    if changed:
        clear_cache()
    return changed


def clear_cache():
    # the API caches of the views that use the EcoTaxa data
    from habhub.ifcb_datasets.api.cache_utils import clear_v2_annotation_cache

    clear_v2_annotation_cache()


def fetch_project(project, client):
    """Everything to sync for a project, fetched from EcoTaxa."""
    info = client.get_project(project.project_id)
    free_columns = {
        "object": info.get("obj_free_cols") or {},
        "sample": info.get("sample_free_cols") or {},
        "acquisition": info.get("acquisition_free_cols") or {},
        "process": info.get("process_free_cols") or {},
    }
    free_fields = {f"fre.{name}": name for name in free_columns["object"]}
    fields = list(OBJECT_FIELDS) + list(IMAGE_FIELDS) + list(free_fields)

    objects = []
    for code, status in STATUS_CODES.items():
        for row in client.query_objects(project.project_id, fields, {"statusfilter": code}):
            objects.append(dict(row, status=status))

    # images after the first, for objects with several. Rare, so the extra
    # images are fetched with a query per rank
    max_images = max((row["obj.imgcount"] or 0 for row in objects), default=0)
    extra_images = {}
    for rank in range(2, max_images + 1):
        for code in STATUS_CODES:
            for row in client.query_objects(
                project.project_id, list(IMAGE_FIELDS), {"statusfilter": code}, img_order=rank
            ):
                if row["img.file_name"]:
                    extra_images.setdefault(row["objid"], []).append((rank, row))

    # the search results don't have the free columns, look up each sample and
    # acquisition for projects that have them
    samples = client.get_samples(project.project_id)
    if free_columns["sample"]:
        samples = [client.get(f"/sample/{sample['sampleid']}") for sample in samples]
    acquisitions = client.get_acquisitions(project.project_id)
    if free_columns["acquisition"]:
        acquisitions = [client.get(f"/acquisition/{acquisition['acquisid']}") for acquisition in acquisitions]

    processes = {}
    if free_columns["process"]:
        # processes are 1:1 with acquisitions, with the same ID
        used = {row["acquisition_id"] for row in objects}
        for acquisition in acquisitions:
            if acquisition["acquisid"] in used:
                processes[acquisition["acquisid"]] = client.get_process(acquisition["acquisid"]).get("free_columns") or {}

    user_names = {
        user_id: client.get_user_name(user_id)
        for user_id in {row["obj.classif_who"] for row in objects if row["obj.classif_who"]}
    }
    return {
        "info": info,
        "free_columns": free_columns,
        "free_fields": free_fields,
        "objects": objects,
        "extra_images": extra_images,
        "samples": samples,
        "acquisitions": acquisitions,
        "processes": processes,
        "user_names": user_names,
    }


def build_object(project, row, data, bins, taxa, species, synced_at):
    fields = {model_field: row[field] for field, model_field in OBJECT_FIELDS.items()}
    for key in ("classif_when", "classif_auto_when"):
        fields[key] = parse_datetime(fields[key])
    fields["objdate"] = parse_date(fields["objdate"])
    fields["objtime"] = parse_time(fields["objtime"])
    for key in ("sunpos", "complement_info", "object_link"):
        fields[key] = fields[key] or ""
    fields["image_count"] = fields["image_count"] or 0
    classif_id = fields.pop("classif_id")

    image = parse_image_pid(fields["orig_id"]) or {}
    bin_data = bins.get(image.get("bin_pid"), {})
    point = None
    if has_location(fields["latitude"], fields["longitude"]):
        point = Point(fields["longitude"], fields["latitude"], srid=4326)
    sample_time = None
    if fields["objdate"]:
        sample_time = datetime.datetime.combine(
            fields["objdate"], fields["objtime"] or datetime.time(), tzinfo=datetime.UTC
        )

    return EcotaxaObject(
        object_id=row["objid"],
        project=project,
        sample_id=row["sample_id"] if row["sample_id"] in data["sample_ids"] else None,
        acquisition_id=row["acquisition_id"] if row["acquisition_id"] in data["acquisition_ids"] else None,
        taxon=taxa.get(classif_id),
        target_species_id=species.get(classif_id),
        status=row["status"],
        classif_who_name=data["user_names"].get(fields["classif_who"], ""),
        point=point or bin_data.get("point"),
        sample_time=sample_time or image.get("sample_time") or bin_data.get("sample_time"),
        free_columns={name: row[field] for field, name in data["free_fields"].items()},
        bin_pid=image.get("bin_pid", ""),
        image_number=image.get("image_number"),
        dataset_id=bin_data.get("dataset_id", ""),
        synced_at=synced_at,
        **fields,
    )


def build_images(row, extra_images):
    images = []
    for rank, image_row in [(1, row), *extra_images.get(row["objid"], [])]:
        if not image_row["img.file_name"]:
            continue
        fields = {model_field: image_row[field] for field, model_field in IMAGE_FIELDS.items()}
        for key in ("orig_file_name", "thumb_file_name"):
            fields[key] = fields[key] or ""
        images.append(EcotaxaImage(object_id=row["objid"], rank=rank, **fields))
    return images


def summarize(objects):
    """Counts of the objects a sync would write, for a dry run."""
    names = dict(TargetSpecies.objects.values_list("id", "species_id"))
    return {
        "objects": len(objects),
        "statuses": dict(Counter(obj.status for obj in objects)),
        "species": dict(Counter(names.get(obj.target_species_id, "(not a TargetSpecies)") for obj in objects)),
        "ifcb_images": sum(1 for obj in objects if obj.bin_pid),
        "bins": len({obj.bin_pid for obj in objects if obj.bin_pid}),
        "bins_in_habhub": len({obj.bin_pid for obj in objects if obj.dataset_id}),
        "with_location": sum(1 for obj in objects if obj.point),
        "ecotaxa_location": sum(1 for obj in objects if has_location(obj.latitude, obj.longitude)),
    }


def upsert(model, rows, unique_fields):
    update_fields = [
        field.name for field in model._meta.concrete_fields
        if not field.primary_key and field.name not in unique_fields
    ]
    model.objects.bulk_create(
        rows, batch_size=2000, update_conflicts=True, unique_fields=unique_fields, update_fields=update_fields
    )


def sync_project(project, client, dry_run=False):
    """
    Replace a project's data with its current EcoTaxa data. A dry run doesn't write
    anything, it returns a summary of the objects instead.
    """
    synced_at = timezone.now()
    data = fetch_project(project, client)
    rows = data["objects"]

    classif_ids = {row["obj.classif_id"] for row in rows if row["obj.classif_id"]}
    update_taxa(client, classif_ids)
    taxa = {taxon.taxon_id: taxon for taxon in EcotaxaTaxon.objects.filter(taxon_id__in=classif_ids)}
    species = taxa_species()
    bins = fetch_bins(
        {image["bin_pid"] for image in (parse_image_pid(row["obj.orig_id"]) for row in rows) if image}
    )

    samples = [
        EcotaxaSample(
            sample_id=sample["sampleid"],
            project=project,
            orig_id=sample.get("orig_id") or "",
            latitude=sample.get("latitude"),
            longitude=sample.get("longitude"),
            dataportal_descriptor=sample.get("dataportal_descriptor") or "",
            free_columns=sample.get("free_columns") or {},
        )
        for sample in data["samples"]
    ]
    data["sample_ids"] = {sample.sample_id for sample in samples}
    acquisitions = [
        EcotaxaAcquisition(
            acquisition_id=acquisition["acquisid"],
            project=project,
            sample_id=acquisition.get("acq_sample_id") if acquisition.get("acq_sample_id") in data["sample_ids"] else None,
            orig_id=acquisition.get("orig_id") or "",
            instrument=acquisition.get("instrument") or "",
            free_columns=acquisition.get("free_columns") or {},
            process_free_columns=data["processes"].get(acquisition["acquisid"], {}),
        )
        for acquisition in data["acquisitions"]
    ]
    data["acquisition_ids"] = {acquisition.acquisition_id for acquisition in acquisitions}
    objects = [build_object(project, row, data, bins, taxa, species, synced_at) for row in rows]
    images = [image for row in rows for image in build_images(row, data["extra_images"])]

    if dry_run:
        return dict(summarize(objects), images=len(images), samples=len(samples), acquisitions=len(acquisitions))

    with transaction.atomic():
        upsert(EcotaxaSample, samples, ["sample_id"])
        upsert(EcotaxaAcquisition, acquisitions, ["acquisition_id"])
        upsert(EcotaxaObject, objects, ["object_id"])
        upsert(EcotaxaImage, images, ["object", "rank"])
        # remove what isn't in EcoTaxa any more, or isn't classified
        EcotaxaObject.objects.filter(project=project, synced_at__lt=synced_at).delete()
        image_keys = {(image.object_id, image.rank) for image in images}
        stale_images = [
            image_id
            for image_id, object_id, rank in EcotaxaImage.objects.filter(object__project=project).values_list("id", "object_id", "rank")
            if (object_id, rank) not in image_keys
        ]
        EcotaxaImage.objects.filter(id__in=stale_images).delete()
        EcotaxaAcquisition.objects.filter(project=project).exclude(acquisition_id__in=data["acquisition_ids"]).delete()
        EcotaxaSample.objects.filter(project=project).exclude(sample_id__in=data["sample_ids"]).delete()

        info = data["info"]
        project.title = (info.get("title") or project.title)[:200]
        project.instrument = (info.get("instrument") or "")[:100]
        project.free_columns = data["free_columns"]
        project.last_synced = synced_at
        project.object_count = len(objects)
        project.last_error = ""
        project.save()

    clear_cache()
    logger.info("Synced %s EcoTaxa objects for project %s", len(objects), project.project_id)
    return len(objects)


def sync_projects(project_id=None, client=None, dry_run=False):
    """
    Sync the active projects, or one project by EcoTaxa ID. Returns {project_id: count},
    or {project_id: summary} for a dry run.
    """
    if client is None:
        client = EcotaxaClient()
    client.login()

    projects = EcotaxaProject.objects.filter(active=True)
    if project_id is not None:
        projects = EcotaxaProject.objects.filter(project_id=project_id)

    counts = {}
    for project in projects:
        try:
            counts[project.project_id] = sync_project(project, client, dry_run)
        except Exception as err:
            logger.exception("EcoTaxa sync failed for project %s", project.project_id)
            if dry_run:
                raise
            project.last_error = str(err)[:2000]
            project.save(update_fields=["last_error"])
            counts[project.project_id] = None
    return counts
