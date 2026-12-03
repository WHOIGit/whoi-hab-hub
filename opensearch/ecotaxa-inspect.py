"""
Print an EcoTaxa project's setup and a few example objects, to check how the
objects can be linked to HABhub IFCB images. Doesn't print the login.

    export ECOTAXA_USERNAME="you@whoi.edu"
    export ECOTAXA_PASSWORD="..."
    python ecotaxa-inspect.py 20740
"""
import json
import os
import sys

import requests

BASE = "https://ecotaxa.obs-vlfr.fr/api"
project_id = int(sys.argv[1]) if len(sys.argv) > 1 else 20740

token = requests.post(
    f"{BASE}/login",
    json={"username": os.environ["ECOTAXA_USERNAME"], "password": os.environ["ECOTAXA_PASSWORD"]},
)
token.raise_for_status()
session = requests.Session()
session.headers["Authorization"] = f"Bearer {token.json()}"

project = session.get(f"{BASE}/projects/{project_id}")
project.raise_for_status()
project = project.json()
print("PROJECT")
for key in ("title", "instrument", "objcount", "pctvalidated", "pctclassified", "access", "status"):
    print(f"  {key}: {project.get(key)}")
for key in ("obj_free_cols", "sample_free_cols", "acquisition_free_cols"):
    print(f"  {key}: {sorted((project.get(key) or {}).keys())}")

fields = [
    "obj.orig_id", "obj.objdate", "obj.objtime", "obj.latitude", "obj.longitude",
    "obj.classif_qual", "obj.classif_auto_score", "obj.classif_when",
    "txo.id", "txo.display_name", "img.file_name", "img.imgcount",
]
for label, filters in (("VALIDATED", {"statusfilter": "V"}), ("ANY STATUS", {})):
    response = session.post(
        f"{BASE}/object_set/{project_id}/query",
        params={"order_field": "-obj.objid", "window_start": 0, "window_size": 5},
        json={**filters, "fields": ",".join(fields)},
    )
    response.raise_for_status()
    data = response.json()
    print(f"\n{label} OBJECTS: {data['total_ids']} total, newest 5:")
    for object_id, sample_id, details in zip(data["object_ids"], data["sample_ids"], data["details"]):
        print(json.dumps({"objid": object_id, "sample_id": sample_id, **dict(zip(fields, details))}, default=str))

samples = session.get(f"{BASE}/samples/search", params={"project_ids": project_id})
if samples.ok:
    print(f"\nSAMPLES: {len(samples.json())} total, first 3:")
    for sample in samples.json()[:3]:
        print("  ", json.dumps({k: sample.get(k) for k in ("sampleid", "orig_id", "latitude", "longitude")}))
