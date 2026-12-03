import datetime
from statistics import mean

from django.contrib.gis.db import models
from django.contrib.postgres.fields import ArrayField
from django.utils import timezone
from django.contrib.postgres.indexes import GinIndex

from habhub.core.models import TargetSpecies, DataLayer, Metric
from habhub.ifcb_datasets.tasks import reset_ifcb_dataset_data
from .managers import BinQuerySet

# IFCB dataset models


class Dataset(models.Model):
    name = models.CharField(max_length=100)
    location = models.CharField(max_length=100, null=False, blank=True)
    geom = models.PointField(srid=4326, null=True, blank=True)
    # base URL for IFCB dashboard for data ingestion
    dashboard_base_url = models.CharField(
        max_length=200, default="https://habon-ifcb.whoi.edu"
    )
    # the lookup name from the IFCB dashboard
    dashboard_id_name = models.CharField(max_length=100)
    # OPTIONAL: public dashboard URL if it differs from data ingestion
    dashboard_public_url = models.URLField(max_length=200, null=False, blank=True)
    fixed_location = models.BooleanField(default=True)
    high_priority_updates = models.BooleanField(default=False)

    # objects = DatasetQuerySet.as_manager()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} - {self.location}"

    def reset_bin_data(self, start_date=None, end_date=None):
        print("Data Reset Method -", self.id)
        print("Dates: ", start_date, end_date)
        reset_ifcb_dataset_data.delay(self.id, start_date, end_date)
        return f"{self.name} data reset started"

    def get_data_layer_metrics(self):
        metrics = Metric.objects.filter(
            data_layers__belongs_to_app=DataLayer.IFCB_DATASETS
        ).distinct()
        return metrics

    def get_max_mean_values(self):
        target_list = TargetSpecies.objects.values_list("species_id", flat=True)
        metrics = self.get_data_layer_metrics()

        # set up data structure to store results
        data_values = []
        max_mean_values = []

        for species in target_list:
            concentration_dict = {
                "species": species,
                "metrics": [
                    {
                        "metric_id": metric.metric_id,
                        "name": metric.name,
                        "units": metric.units,
                        "values": [],
                    }
                    for metric in metrics
                ],
            }
            data_values.append(concentration_dict)

        if self.bins.exists():

            bins_qs = self.bins.all()

            for bin in bins_qs:
                if bin.cell_concentration_data:
                    for datapoint in bin.cell_concentration_data:
                        item = next(
                            (
                                item
                                for item in data_values
                                if item["species"] == datapoint["species"]
                            ),
                            None,
                        )

                        if item:
                            for metric in metrics:
                                metric_item = next(
                                    (
                                        metric_item
                                        for metric_item in item["metrics"]
                                        if metric_item["metric_id"] == metric.metric_id
                                    ),
                                    None,
                                )

                                try:
                                    metric_item["values"].append(
                                        int(datapoint[metric.metric_id])
                                    )
                                except Exception as e:
                                    pass

            for item in data_values:
                data_list = []

                for metric_item in item["metrics"]:
                    metric_data = {
                        "metric_id": metric_item["metric_id"],
                        "metric_name": metric_item["name"],
                        "max_value": 0,
                        "mean_value": 0,
                        "units": metric_item["units"],
                    }
                    if metric_item["values"]:
                        metric_data["max_value"] = max(metric_item["values"])
                        metric_data["mean_value"] = mean(metric_item["values"])

                    data_list.append(metric_data)
                # data_list.append(biovolumes)
                data_dict = {"species": item["species"], "data": data_list}
                max_mean_values.append(data_dict)

        return max_mean_values


class Bin(models.Model):
    # the primary ID from the IFCB dashboard
    pid = models.CharField(max_length=100, unique=True, db_index=True)
    geom = models.PointField(srid=4326, null=True, blank=True)
    geom_s2_token = models.CharField(
        max_length=100, db_index=True, null=True, blank=True
    )
    dataset = models.ForeignKey(Dataset, related_name="bins", on_delete=models.CASCADE)
    sample_time = models.DateTimeField(default=timezone.now, db_index=True)
    ifcb = models.PositiveIntegerField(null=True, blank=True)
    ml_analyzed = models.DecimalField(
        max_digits=17, decimal_places=14, null=True, blank=True
    )
    depth = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    cruise = models.CharField(max_length=50, null=False, blank=True)
    cast = models.CharField(max_length=50, null=False, blank=True)
    niskin = models.CharField(max_length=50, null=False, blank=True)
    sample_type = models.CharField(max_length=50, null=False, blank=True)
    n_images = models.PositiveIntegerField(null=True, blank=True)
    skip = models.BooleanField(default=False)
    species_found = ArrayField(
        models.CharField(max_length=500), null=True, blank=True, default=None
    )
    # cell_concentration: cells/L (image_numbers / bin.ml_analyzed) * 1000
    cell_concentration_data = models.JSONField(null=True)
    created_at = models.DateTimeField(default=timezone.now)

    objects = BinQuerySet.as_manager()

    class Meta:
        ordering = ["-sample_time"]
        get_latest_by = "sample_time"
        # Creates a GIN index on the entire JSONField
        indexes = [
            GinIndex(fields=['cell_concentration_data'], name='cell_concentration_gin_idx')
        ]

    def __str__(self):
        return self.pid

    def get_concentration_units(self):
        return "cells/L"

    def get_concentration_data_by_species(self, species):
        if self.cell_concentration_data:
            item = next(
                (
                    item
                    for item in self.cell_concentration_data
                    if item["species"] == species
                ),
                False,
            )
            return item
        return None


class AutoclassScore(models.Model):
    # the primary ID from the IFCB dashboard, also denotes the image file name
    pid = models.CharField(max_length=100, unique=True, db_index=True)
    score = models.DecimalField(max_digits=7, decimal_places=6, db_index=True)
    species = models.ForeignKey(
        TargetSpecies, related_name="autoclass_scores", on_delete=models.CASCADE
    )
    bin = models.ForeignKey(
        Bin, related_name="autoclass_scores", on_delete=models.CASCADE
    )

    class Meta:
        ordering = ["-pid"]
            

# EcoTaxa annotations
# The sync_ecotaxa_annotations task copies the validated and dubious objects of
# each active EcotaxaProject to the "ecotaxa-annotations" Opensearch index.


class EcotaxaProject(models.Model):
    project_id = models.PositiveIntegerField(
        unique=True, help_text="The numeric EcoTaxa project ID, from the project's URL"
    )
    title = models.CharField(max_length=200, blank=True, help_text="Filled in from EcoTaxa")
    active = models.BooleanField(
        default=True, help_text="Sync the project's annotations to HABhub every night"
    )
    last_synced = models.DateTimeField(null=True, blank=True)
    annotation_count = models.PositiveIntegerField(
        default=0, help_text="Validated and dubious objects found by the last sync"
    )
    skipped_count = models.PositiveIntegerField(
        default=0, help_text="Objects the last sync skipped, their EcoTaxa ID isn't an IFCB image pid"
    )
    last_error = models.TextField(blank=True)

    class Meta:
        ordering = ["project_id"]
        verbose_name = "EcoTaxa project"

    def __str__(self):
        return f"{self.project_id} {self.title}".strip()


class EcotaxaTaxon(models.Model):
    # An EcoTaxa category, and the HABhub TargetSpecies it counts as.
    # The sync adds the categories it finds, matched to a TargetSpecies by name,
    # including the category's parents: "Karenia mikimotoi" matches "Karenia".
    # A category without a TargetSpecies uses its nearest parent category's, so
    # parent categories can be added by EcoTaxa ID to map all their children.
    taxon_id = models.PositiveIntegerField(unique=True, help_text="The EcoTaxa category ID")
    name = models.CharField(max_length=200)
    display_name = models.CharField(max_length=200, blank=True)
    lineage = ArrayField(models.CharField(max_length=200), default=list, blank=True)
    id_lineage = ArrayField(models.PositiveIntegerField(), default=list, blank=True)
    target_species = models.ForeignKey(
        TargetSpecies,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ecotaxa_taxa",
        help_text="Annotations in this category count as this species. Changes apply after the next sync.",
    )

    class Meta:
        ordering = ["name"]
        verbose_name = "EcoTaxa category"
        verbose_name_plural = "EcoTaxa categories"

    def __str__(self):
        return self.display_name or self.name
