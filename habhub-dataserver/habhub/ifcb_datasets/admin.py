from django.contrib.gis import admin
from leaflet.admin import LeafletGeoAdmin

from .models import *
from .forms import DatasetForm

# Register models here.
class DatasetAdmin(LeafletGeoAdmin):
    form = DatasetForm
    list_display = (
        "name",
        "location",
        "dashboard_base_url",
        "dashboard_id_name",
        "fixed_location",
        "high_priority_updates",
        "geom",    
    )
    list_editable = ("geom",)


class BinAdmin(admin.ModelAdmin):
    search_fields = ["pid"]
    list_display = ("pid", "dataset", "sample_time")
    list_filter = ("dataset",)
    # filter_horizontal = ('shellfish_areas', )


class AutoclassScoreAdmin(admin.ModelAdmin):
    search_fields = ["pid"]
    list_display = ("bin", "pid", "score", "species")
    list_filter = ("species",)


admin.site.register(Dataset, DatasetAdmin)
admin.site.register(Bin, BinAdmin)
admin.site.register(AutoclassScore, AutoclassScoreAdmin)


@admin.register(EcotaxaProject)
class EcotaxaProjectAdmin(admin.ModelAdmin):
    list_display = ("project_id", "title", "active", "last_synced", "annotation_count", "skipped_count")
    readonly_fields = ("title", "last_synced", "annotation_count", "skipped_count", "last_error")
    actions = ["sync_now"]

    @admin.action(description="Sync the annotations now")
    def sync_now(self, request, queryset):
        from .tasks import sync_ecotaxa_annotations

        for project in queryset:
            sync_ecotaxa_annotations.delay(project.project_id)
        self.message_user(request, f"Started syncing {queryset.count()} project(s)")


@admin.register(EcotaxaTaxon)
class EcotaxaTaxonAdmin(admin.ModelAdmin):
    search_fields = ["name", "display_name", "taxon_id"]
    list_display = ("display_name", "taxon_id", "target_species")
    list_editable = ("target_species",)
    list_filter = ("target_species",)
    readonly_fields = ("lineage", "id_lineage")
