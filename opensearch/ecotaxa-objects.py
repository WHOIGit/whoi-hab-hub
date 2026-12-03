"""
Query objects in an EcoTaxa project with POST /object_set/{project_id}/query
https://ecotaxa.obs-vlfr.fr/api/docs#/objects/get_object_set

Set your EcoTaxa login in the environment, don't save it in this file:
    export ECOTAXA_USERNAME="you@whoi.edu"
    export ECOTAXA_PASSWORD="..."
"""
import csv
import os

import requests

BASE = "https://ecotaxa.obs-vlfr.fr/api"
project_id = 20825

# Fields to return for each object. Prefixes: "obj." object, "img." image,
# "txo." taxonomy category, "fre." the project's free fields (ex: fre.area)
FIELDS = [
    "obj.orig_id",
    "obj.objdate",
    "obj.objtime",
    "obj.latitude",
    "obj.longitude",
    "obj.classif_qual",
    "obj.classif_auto_score",
    "txo.display_name",
    "img.file_name",
]

# Filters, all optional. See ProjectFilters in the API docs for the full list
FILTERS = {
    # "statusfilter": "V",  # V = validated only, P = predicted, NV = not validated
    # "fromdate": "2025-06-01",
    # "todate": "2025-08-31",
    # "taxo": "12345,67890",  # numeric taxonomy IDs
    # "taxochild": "Y",  # also include child categories of taxo
    # "samples": "123,456",  # numeric sample IDs
}

PAGE_SIZE = 10000
OUTPUT_FILE = f"ecotaxa_{project_id}_objects.csv"


def login():
    response = requests.post(
        f"{BASE}/login",
        json={
            "username": os.environ["ECOTAXA_USERNAME"],
            "password": os.environ["ECOTAXA_PASSWORD"],
        },
    )
    response.raise_for_status()
    # the response is the token string
    return response.json()


def query_objects(session, project_id, fields, filters, page_size=PAGE_SIZE):
    """Yield one dict per object, fetching page_size objects per request."""
    window_start = 0
    while True:
        response = session.post(
            f"{BASE}/object_set/{project_id}/query",
            params={
                # objid is unique, so the pages don't overlap or skip objects
                "order_field": "obj.objid",
                "window_start": window_start,
                "window_size": page_size,
            },
            # fields go in the body, a long list can be too long for the URL
            json={**filters, "fields": ",".join(fields)},
        )
        response.raise_for_status()
        data = response.json()
        if window_start == 0:
            print(f"{data['total_ids']} objects match the filters")

        for object_id, details in zip(data["object_ids"], data["details"]):
            yield {"objid": object_id, **dict(zip(fields, details))}

        window_start += len(data["object_ids"])
        if not data["object_ids"] or window_start >= data["total_ids"]:
            break
        print(f"fetched {window_start} of {data['total_ids']}")


if __name__ == "__main__":
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {login()}"

    with open(OUTPUT_FILE, "w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=["objid", *FIELDS])
        writer.writeheader()
        count = 0
        for row in query_objects(session, project_id, FIELDS, FILTERS):
            writer.writerow(row)
            count += 1

    print(f"Saved {count} objects to {OUTPUT_FILE}")
