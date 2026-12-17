# EcoTaxa data layer: copies of the classified objects of the active EcoTaxa projects,
# with their images, samples, acquisitions and categories. The sync_ecotaxa task
# replaces each project's data every night, see habhub/ecotaxa/sync.py.
# EcoTaxa API docs: https://ecotaxa.obs-vlfr.fr/api/docs
from django.conf import settings
from django.contrib.gis.db import models
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex

from habhub.core.models import TargetSpecies

STATUS_PREDICTED = "predicted"
STATUS_VALIDATED = "validated"
STATUS_DUBIOUS = "dubious"
# EcoTaxa classification status codes ("classif_qual"). Objects without a
# classification aren't synced
STATUS_CODES = {"P": STATUS_PREDICTED, "V": STATUS_VALIDATED, "D": STATUS_DUBIOUS}
STATUSES = tuple(STATUS_CODES.values())
# the statuses set by a person, the "annotations" of the IFCB layer
ANNOTATION_STATUSES = (STATUS_VALIDATED, STATUS_DUBIOUS)


class EcotaxaProject(models.Model):
    project_id = models.PositiveIntegerField(
        unique=True, help_text="The numeric EcoTaxa project ID, from the project's URL"
    )
    title = models.CharField(max_length=200, blank=True, help_text="Filled in from EcoTaxa")
    active = models.BooleanField(default=True, help_text="Sync the project to HABhub every night")
    instrument = models.CharField(max_length=100, blank=True, help_text="Filled in from EcoTaxa")
    # the names of the project's free columns at each level, by EcoTaxa column:
    # {"object": {"area": "n01", ...}, "sample": {...}, "acquisition": {...}, "process": {...}}
    free_columns = models.JSONField(default=dict, blank=True, help_text="Filled in from EcoTaxa")
    last_synced = models.DateTimeField(null=True, blank=True)
    object_count = models.PositiveIntegerField(
        default=0, help_text="Classified (predicted, validated or dubious) objects found by the last sync"
    )
    last_error = models.TextField(blank=True)

    class Meta:
        ordering = ["project_id"]
        verbose_name = "EcoTaxa project"

    def __str__(self):
        return f"{self.project_id} {self.title}".strip()

    @property
    def url(self):
        return f"{settings.ECOTAXA_URL}/prj/{self.project_id}"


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
    aphia_id = models.PositiveIntegerField(null=True, blank=True, help_text="WoRMS AphiaID")
    rank = models.CharField(max_length=50, blank=True)
    # EcoTaxa category type (P: phylogenetic, M: morphological) and status (A: active)
    taxon_type = models.CharField(max_length=1, blank=True)
    taxon_status = models.CharField(max_length=1, blank=True)
    target_species = models.ForeignKey(
        TargetSpecies,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ecotaxa_taxa",
        help_text="Objects in this category, and child categories without their own, count as this species.",
    )

    class Meta:
        ordering = ["name"]
        verbose_name = "EcoTaxa category"
        verbose_name_plural = "EcoTaxa categories"

    def __str__(self):
        return self.display_name or self.name


class EcotaxaSample(models.Model):
    # an EcoTaxa sample, an IFCB Bin in IFCB projects
    sample_id = models.BigIntegerField(primary_key=True, help_text="The EcoTaxa sample ID")
    project = models.ForeignKey(EcotaxaProject, on_delete=models.CASCADE, related_name="samples")
    orig_id = models.CharField(max_length=255, db_index=True)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    dataportal_descriptor = models.TextField(blank=True)
    free_columns = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["sample_id"]
        verbose_name = "EcoTaxa sample"

    def __str__(self):
        return self.orig_id


class EcotaxaAcquisition(models.Model):
    acquisition_id = models.BigIntegerField(primary_key=True, help_text="The EcoTaxa acquisition ID")
    project = models.ForeignKey(EcotaxaProject, on_delete=models.CASCADE, related_name="acquisitions")
    sample = models.ForeignKey(
        EcotaxaSample, null=True, blank=True, on_delete=models.CASCADE, related_name="acquisitions"
    )
    orig_id = models.CharField(max_length=255)
    instrument = models.CharField(max_length=100, blank=True)
    free_columns = models.JSONField(default=dict, blank=True)
    # EcoTaxa processes are 1:1 with acquisitions, only fetched for projects with
    # process free columns
    process_free_columns = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["acquisition_id"]
        verbose_name = "EcoTaxa acquisition"

    def __str__(self):
        return self.orig_id


class EcotaxaObject(models.Model):
    # a classified EcoTaxa object, an image in IFCB projects. Field names follow the
    # EcoTaxa "obj." fields, see the object_set query API
    object_id = models.BigIntegerField(primary_key=True, help_text="The EcoTaxa object ID (objid)")
    project = models.ForeignKey(EcotaxaProject, on_delete=models.CASCADE, related_name="ecotaxa_objects")
    sample = models.ForeignKey(
        EcotaxaSample, null=True, blank=True, on_delete=models.SET_NULL, related_name="ecotaxa_objects"
    )
    acquisition = models.ForeignKey(
        EcotaxaAcquisition, null=True, blank=True, on_delete=models.SET_NULL, related_name="ecotaxa_objects"
    )
    orig_id = models.CharField(max_length=255, db_index=True)
    # classification
    taxon = models.ForeignKey(
        EcotaxaTaxon, null=True, blank=True, on_delete=models.SET_NULL, related_name="ecotaxa_objects"
    )
    # the TargetSpecies of the category, or its nearest parent category's
    target_species = models.ForeignKey(
        TargetSpecies, null=True, blank=True, on_delete=models.SET_NULL, related_name="ecotaxa_objects"
    )
    status = models.CharField(max_length=10, choices=[(status, status) for status in STATUSES], db_index=True)
    classif_who = models.PositiveIntegerField(null=True, blank=True, help_text="EcoTaxa user ID")
    classif_who_name = models.CharField(max_length=200, blank=True)
    classif_when = models.DateTimeField(null=True, blank=True)
    classif_score = models.FloatField(null=True, blank=True)
    classif_auto_id = models.PositiveIntegerField(null=True, blank=True, help_text="EcoTaxa category ID")
    classif_auto_score = models.FloatField(null=True, blank=True)
    classif_auto_when = models.DateTimeField(null=True, blank=True)
    classif_crossvalidation_id = models.PositiveIntegerField(null=True, blank=True)
    # location and time. latitude/longitude are EcoTaxa's, the point falls back to the
    # IFCB Bin's location if they're missing or 0,0
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    point = models.PointField(srid=4326, null=True, blank=True)
    objdate = models.DateField(null=True, blank=True)
    objtime = models.TimeField(null=True, blank=True)
    # objdate + objtime as UTC, or the IFCB Bin's sample time
    sample_time = models.DateTimeField(null=True, blank=True, db_index=True)
    depth_min = models.FloatField(null=True, blank=True)
    depth_max = models.FloatField(null=True, blank=True)
    sunpos = models.CharField(max_length=1, blank=True, help_text="D: day, U: dusk, N: night, A: dawn")
    complement_info = models.TextField(blank=True)
    object_link = models.URLField(max_length=1000, blank=True)
    image_count = models.PositiveIntegerField(default=0)
    # the project's object free columns by name
    free_columns = models.JSONField(default=dict, blank=True)
    # IFCB image, from orig_id like D20241120T164038_IFCB193_05067
    bin_pid = models.CharField(max_length=100, blank=True, db_index=True)
    image_number = models.PositiveIntegerField(null=True, blank=True)
    # IFCB Dashboard dataset of the Bin, if it's in the IFCB summary index
    dataset_id = models.CharField(max_length=100, blank=True, db_index=True)
    synced_at = models.DateTimeField()

    class Meta:
        ordering = ["object_id"]
        verbose_name = "EcoTaxa object"
        indexes = [GinIndex(fields=["free_columns"], name="ecotaxa_obj_free_columns_gin")]

    def __str__(self):
        return self.orig_id


class EcotaxaImage(models.Model):
    object = models.ForeignKey(EcotaxaObject, on_delete=models.CASCADE, related_name="images")
    rank = models.PositiveSmallIntegerField(help_text="EcoTaxa imgrank, 1 is the visible image")
    image_id = models.BigIntegerField(null=True, blank=True, help_text="EcoTaxa imgid")
    file_name = models.CharField(max_length=255)
    orig_file_name = models.CharField(max_length=255, blank=True)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    thumb_file_name = models.CharField(max_length=255, blank=True)
    thumb_width = models.PositiveIntegerField(null=True, blank=True)
    thumb_height = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["object", "rank"]
        constraints = [models.UniqueConstraint(fields=["object", "rank"], name="ecotaxa_image_object_rank")]

    def __str__(self):
        return self.file_name

    @property
    def url(self):
        # public projects' images are served from the EcoTaxa vault
        return f"{settings.ECOTAXA_URL}/vault/{self.file_name}"

    @property
    def thumb_url(self):
        return f"{settings.ECOTAXA_URL}/vault/{self.thumb_file_name}" if self.thumb_file_name else None
