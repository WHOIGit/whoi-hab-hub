from django.contrib.gis import admin

from .models import EcotaxaAcquisition, EcotaxaImage, EcotaxaObject, EcotaxaProject, EcotaxaSample, EcotaxaTaxon


@admin.register(EcotaxaProject)
class EcotaxaProjectAdmin(admin.ModelAdmin):
    list_display = ("project_id", "title", "instrument", "active", "last_synced", "object_count")
    readonly_fields = ("title", "instrument", "free_columns", "last_synced", "object_count", "last_error")
    actions = ["sync_now"]

    @admin.action(description="Sync the project now")
    def sync_now(self, request, queryset):
        from .tasks import sync_ecotaxa

        for project in queryset:
            sync_ecotaxa.delay(project.project_id)
        self.message_user(request, f"Started syncing {queryset.count()} project(s)")


@admin.register(EcotaxaTaxon)
class EcotaxaTaxonAdmin(admin.ModelAdmin):
    search_fields = ["name", "display_name", "taxon_id"]
    list_display = ("display_name", "taxon_id", "rank", "target_species")
    list_editable = ("target_species",)
    list_filter = ("target_species",)
    readonly_fields = ("lineage", "id_lineage", "aphia_id", "rank", "taxon_type", "taxon_status")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # objects count as their category's TargetSpecies, or a parent category's
        from .sync import update_object_species

        update_object_species()

    def delete_model(self, request, obj):
        super().delete_model(request, obj)
        from .sync import update_object_species

        update_object_species()


class EcotaxaImageInline(admin.TabularInline):
    model = EcotaxaImage
    extra = 0
    readonly_fields = [field.name for field in EcotaxaImage._meta.fields]
    can_delete = False


# the synced data is read only, the sync replaces it
class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(EcotaxaObject)
class EcotaxaObjectAdmin(ReadOnlyAdmin, admin.GISModelAdmin):
    list_display = ("orig_id", "taxon", "target_species", "status", "sample_time", "project")
    list_filter = ("status", "project", "target_species")
    search_fields = ["orig_id", "bin_pid", "object_id"]
    list_select_related = ("taxon", "target_species", "project")
    raw_id_fields = ("sample", "acquisition", "taxon")
    inlines = [EcotaxaImageInline]


@admin.register(EcotaxaSample)
class EcotaxaSampleAdmin(ReadOnlyAdmin):
    list_display = ("orig_id", "sample_id", "project")
    list_filter = ("project",)
    search_fields = ["orig_id", "sample_id"]


@admin.register(EcotaxaAcquisition)
class EcotaxaAcquisitionAdmin(ReadOnlyAdmin):
    list_display = ("orig_id", "acquisition_id", "instrument", "project")
    list_filter = ("project",)
    search_fields = ["orig_id", "acquisition_id"]
    raw_id_fields = ("sample",)
