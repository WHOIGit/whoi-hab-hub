import datetime

from django.contrib.gis.geos import Polygon
from django.db.models import Q
from rest_framework.exceptions import ValidationError

from habhub.core.models import TargetSpecies
from habhub.ifcb_datasets.api2.mixins import get_bounding_box, get_seasonal_ranges
from ..models import STATUSES, EcotaxaObject


def split_param(value):
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def parse_date(params, name):
    value = params.get(name)
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValidationError({name: "Use a YYYY-MM-DD date"})


def parse_ints(params, name):
    try:
        return [int(value) for value in split_param(params.get(name))]
    except ValueError:
        raise ValidationError({name: "Use numeric IDs, comma separated"})


# Query param filters for the EcoTaxa objects, shared by the EcoTaxa views. Unlike
# the IFCB views there's no default date range, every object is returned without
# start_date/end_date.
#   start_date, end_date: sample date range, YYYY-MM-DD, inclusive
#   seasonal, exclude_month_range: the same part of each year, like the IFCB views
#   bbox_sw, bbox_ne: "lng,lat" map bounds
#   project_id: EcoTaxa project IDs
#   taxon_id: EcoTaxa category IDs, including their child categories
#   species: TargetSpecies IDs
#   status: predicted, validated and/or dubious, default all
#   dataset_id: IFCB Dashboard dataset IDs
#   bin_pid: IFCB Bin pids
class EcotaxaFiltersMixin:
    def filter_objects(self, objects=None):
        objects = EcotaxaObject.objects.all() if objects is None else objects
        params = self.request.query_params

        start_date = parse_date(params, "start_date")
        end_date = parse_date(params, "end_date")
        if start_date:
            objects = objects.filter(sample_time__date__gte=start_date)
        if end_date:
            objects = objects.filter(sample_time__date__lte=end_date)
        if params.get("seasonal") == "true" and start_date and end_date:
            seasons = Q()
            for season in get_seasonal_ranges(
                start_date, end_date, params.get("exclude_month_range") == "true"
            ):
                seasons |= Q(sample_time__date__gte=season["gte"], sample_time__date__lte=season["lte"])
            objects = objects.filter(seasons)

        if params.get("bbox_sw") and params.get("bbox_ne"):
            box = get_bounding_box(params["bbox_sw"], params["bbox_ne"])
            if box:
                (west, south), (east, north) = box["bottom_left"], box["top_right"]
                if west <= east:
                    area = Q(point__intersects=Polygon.from_bbox((west, south, east, north)))
                else:
                    # crosses the 180 degree meridian
                    area = Q(point__intersects=Polygon.from_bbox((west, south, 180, north))) | Q(
                        point__intersects=Polygon.from_bbox((-180, south, east, north))
                    )
                objects = objects.filter(area)

        project_ids = parse_ints(params, "project_id")
        if project_ids:
            objects = objects.filter(project__project_id__in=project_ids)

        taxon_ids = parse_ints(params, "taxon_id")
        if taxon_ids:
            # a category's id_lineage includes itself and all its parents
            objects = objects.filter(taxon__id_lineage__overlap=taxon_ids)

        species = split_param(params.get("species"))
        if species:
            known = set(TargetSpecies.objects.filter(species_id__in=species).values_list("species_id", flat=True))
            unknown = [value for value in species if value not in known]
            if unknown:
                raise ValidationError(
                    {"species": f"Unknown species: {', '.join(unknown)}. Use TargetSpecies species IDs"}
                )
            objects = objects.filter(target_species__species_id__in=species)

        statuses = split_param(params.get("status"))
        if statuses:
            unknown = [value for value in statuses if value not in STATUSES]
            if unknown:
                raise ValidationError({"status": f"Use {', '.join(STATUSES)}, comma separated"})
            objects = objects.filter(status__in=statuses)

        dataset_ids = split_param(params.get("dataset_id"))
        if dataset_ids:
            objects = objects.filter(dataset_id__in=dataset_ids)
        bin_pids = split_param(params.get("bin_pid"))
        if bin_pids:
            objects = objects.filter(bin_pid__in=bin_pids)
        return objects
