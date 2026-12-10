"""
Sync human annotations of IFCB images from EcoTaxa projects to the
"ecotaxa-annotations" Opensearch index.

Each sync fetches all the validated and dubious objects of a project and replaces
the project's documents, so reclassified, reverted or deleted objects are updated
too. A project with 15,000 annotations takes a few requests to EcoTaxa.

EcoTaxa API docs: https://ecotaxa.obs-vlfr.fr/api/docs
"""
import logging
import re

import requests
from django.conf import settings
from django.utils import timezone
from opensearchpy import helpers

from habhub.core.models import TargetSpecies
from .api.cache_utils import clear_v2_annotation_cache
from .models import EcotaxaProject, EcotaxaTaxon
from .opensearch import (
    ANNOTATIONS_INDEX_NAME,
    ANNOTATION_DUBIOUS,
    ANNOTATION_VALIDATED,
    SUMMARY_INDEX_NAME,
    create_annotations_index,
)

logger = logging.getLogger(__name__)

# EcoTaxa status codes ("classif_qual") of the objects to sync
STATUS_CODES = {"V": ANNOTATION_VALIDATED, "D": ANNOTATION_DUBIOUS}
OBJECT_FIELDS = [
    "obj.orig_id",
    "obj.latitude",
    "obj.longitude",
    "obj.classif_id",
    "obj.classif_when",
]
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

    def get_project(self, project_id):
        response = self.session.get(f"{self.base_url}/projects/{project_id}", timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def query_objects(self, project_id, fields, filters):
        """Yield a dict of the fields for each object matching the filters."""
        window_start = 0
        while True:
            response = self.session.post(
                f"{self.base_url}/object_set/{project_id}/query",
                params={
                    # objid is unique, so pages don't overlap or skip objects
                    "order_field": "obj.objid",
                    "window_start": window_start,
                    "window_size": self.page_size,
                },
                json={**filters, "fields": ",".join(fields)},
                timeout=self.timeout,
            )
            response.raise_for_status()
            data = response.json()
            for object_id, details in zip(data["object_ids"], data["details"]):
                yield {"objid": object_id, **dict(zip(fields, details))}

            window_start += len(data["object_ids"])
            if not data["object_ids"] or window_start >= data["total_ids"]:
                return

    def get_taxa(self, taxon_ids):
        """EcoTaxa categories with their lineage, by ID."""
        taxa = []
        taxon_ids = sorted(taxon_ids)
        for start in range(0, len(taxon_ids), 100):
            response = self.session.get(
                f"{self.base_url}/taxon_set/query",
                params={"ids": ",".join(str(taxon_id) for taxon_id in taxon_ids[start:start + 100])},
                timeout=self.timeout,
            )
            response.raise_for_status()
            taxa.extend(response.json())
        return taxa


def parse_image_pid(orig_id):
    """The bin pid, image number and sample time of an IFCB image pid, or None."""
    match = IMAGE_PID_RE.match(orig_id or "")
    if not match:
        return None
    bin_pid, year, month, day, hour, minute, second, image_number = match.groups()
    return {
        "binPid": bin_pid,
        "imageNumber": int(image_number),
        "sampleTime": f"{year}-{month}-{day}T{hour}:{minute}:{second}Z",
    }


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


def add_taxa(client, taxon_ids):
    """Add the EcoTaxa categories that aren't in the database yet."""
    new_ids = set(taxon_ids) - set(
        EcotaxaTaxon.objects.filter(taxon_id__in=taxon_ids).values_list("taxon_id", flat=True)
    )
    if not new_ids:
        return
    target_species = list(TargetSpecies.objects.all())
    for taxon in client.get_taxa(new_ids):
        EcotaxaTaxon.objects.get_or_create(
            taxon_id=taxon["id"],
            defaults={
                "name": taxon["name"],
                "display_name": taxon.get("display_name") or taxon["name"],
                "lineage": taxon.get("lineage") or [taxon["name"]],
                "id_lineage": taxon.get("id_lineage") or [taxon["id"]],
                "target_species": match_target_species(taxon.get("lineage") or [taxon["name"]], target_species),
            },
        )


def taxa_species(taxon_ids):
    """
    {taxon_id: (taxon, species_id)} for the categories. A category without a
    TargetSpecies uses its nearest parent category's.
    """
    taxa = {taxon.taxon_id: taxon for taxon in EcotaxaTaxon.objects.filter(taxon_id__in=taxon_ids)}
    parent_ids = {parent_id for taxon in taxa.values() for parent_id in taxon.id_lineage}
    mapped = dict(
        EcotaxaTaxon.objects.filter(taxon_id__in=parent_ids | set(taxon_ids), target_species__isnull=False)
        .values_list("taxon_id", "target_species__species_id")
    )
    result = {}
    for taxon_id, taxon in taxa.items():
        species = next(
            (mapped[parent_id] for parent_id in (taxon.id_lineage or [taxon_id]) if parent_id in mapped),
            None,
        )
        result[taxon_id] = (taxon, species)
    return result


def bin_datasets(os_client, bin_pids):
    """{bin pid: HABhub dataset ID} for the Bins in the summary index."""
    datasets = {}
    bin_pids = sorted(bin_pids)
    for start in range(0, len(bin_pids), 1000):
        chunk = bin_pids[start:start + 1000]
        response = os_client.search(
            index=SUMMARY_INDEX_NAME,
            body={
                "size": len(chunk),
                "_source": ["binPid", "datasetId"],
                "query": {"terms": {"binPid": chunk}},
            },
            request_timeout=60,
        )
        for hit in response["hits"]["hits"]:
            datasets[hit["_source"]["binPid"]] = hit["_source"].get("datasetId")
    return datasets


def build_documents(project_id, objects, os_client, synced_at):
    taxa = taxa_species({obj["obj.classif_id"] for obj in objects})
    datasets = bin_datasets(os_client, {obj["image"]["binPid"] for obj in objects})
    for obj in objects:
        taxon, species = taxa.get(obj["obj.classif_id"], (None, None))
        point = None
        if obj["obj.latitude"] is not None and obj["obj.longitude"] is not None:
            point = {"lat": obj["obj.latitude"], "lon": obj["obj.longitude"]}
        yield {
            "_index": ANNOTATIONS_INDEX_NAME,
            "_id": f"{project_id}_{obj['objid']}",
            "_source": {
                "imagePid": obj["obj.orig_id"],
                **obj["image"],
                "datasetId": datasets.get(obj["image"]["binPid"]),
                "point": point,
                "status": obj["status"],
                "species": species,
                "taxonId": obj["obj.classif_id"],
                "taxonName": taxon.display_name if taxon else None,
                "taxonLineage": taxon.lineage if taxon else [],
                "annotatedAt": obj["obj.classif_when"],
                "projectId": project_id,
                "objectId": obj["objid"],
                "syncedAt": synced_at,
            },
        }


def summarize(documents):
    """Counts of the documents a sync would write, for a dry run."""
    from collections import Counter

    sources = [document["_source"] for document in documents]
    return {
        "annotations": len(sources),
        "statuses": dict(Counter(source["status"] for source in sources)),
        "species": dict(Counter(source["species"] or "(not a TargetSpecies)" for source in sources)),
        "bins": len({source["binPid"] for source in sources}),
        "bins_in_habhub": len({source["binPid"] for source in sources if source["datasetId"]}),
        "datasets": dict(Counter(source["datasetId"] for source in sources)),
    }


def sync_project(project, client, os_client, dry_run=False):
    """
    Replace a project's documents in the annotations index with its current
    annotations. A dry run doesn't write to Opensearch, it returns a summary of the
    documents instead.
    """
    synced_at = timezone.now().isoformat()
    info = client.get_project(project.project_id)

    objects = []
    skipped = 0
    for code, status in STATUS_CODES.items():
        for obj in client.query_objects(project.project_id, OBJECT_FIELDS, {"statusfilter": code}):
            image = parse_image_pid(obj["obj.orig_id"])
            if not image or obj["obj.classif_id"] is None:
                skipped += 1
                continue
            objects.append(dict(obj, status=status, image=image))

    add_taxa(client, {obj["obj.classif_id"] for obj in objects})
    if dry_run:
        summary = summarize(list(build_documents(project.project_id, objects, os_client, synced_at)))
        summary["skipped"] = skipped
        return summary

    create_annotations_index(os_client)
    helpers.bulk(
        os_client,
        build_documents(project.project_id, objects, os_client, synced_at),
        chunk_size=1000,
        request_timeout=120,
    )
    # remove the objects that aren't annotated any more. Only runs after every
    # object was fetched and written, a failed sync leaves the old documents
    os_client.delete_by_query(
        index=ANNOTATIONS_INDEX_NAME,
        body={
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"projectId": project.project_id}},
                        {"range": {"syncedAt": {"lt": synced_at}}},
                    ]
                }
            }
        },
        refresh=True,
        request_timeout=120,
    )

    project.title = info.get("title", project.title)[:200]
    project.last_synced = synced_at
    project.annotation_count = len(objects)
    project.skipped_count = skipped
    project.last_error = ""
    project.save()
    clear_v2_annotation_cache()
    logger.info("Synced %s EcoTaxa annotations for project %s, skipped %s", len(objects), project.project_id, skipped)
    return len(objects)


def sync_projects(project_id=None, client=None, os_client=None, dry_run=False):
    """
    Sync the active projects, or one project by EcoTaxa ID. Returns {project_id: count},
    or {project_id: summary} for a dry run.
    """
    if os_client is None:
        from .api2.views import connect_opensearch

        os_client = connect_opensearch()
    if client is None:
        client = EcotaxaClient()
    client.login()

    projects = EcotaxaProject.objects.filter(active=True)
    if project_id is not None:
        projects = EcotaxaProject.objects.filter(project_id=project_id)

    counts = {}
    for project in projects:
        try:
            counts[project.project_id] = sync_project(project, client, os_client, dry_run)
        except Exception as err:
            logger.exception("EcoTaxa sync failed for project %s", project.project_id)
            if dry_run:
                raise
            project.last_error = str(err)[:2000]
            project.save(update_fields=["last_error"])
            counts[project.project_id] = None
    return counts
