# Moves EcotaxaProject and EcotaxaTaxon from the ifcb_datasets app without touching
# the database: this app takes over the existing tables, then ifcb_datasets 0028
# removes them from its state, and 0002 renames the tables.
import django.contrib.postgres.fields
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("core", "0024_mapbookmark_bbox"),
        ("ifcb_datasets", "0027_ecotaxa"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="EcotaxaProject",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("project_id", models.PositiveIntegerField(unique=True)),
                        ("title", models.CharField(blank=True, max_length=200)),
                        ("active", models.BooleanField(default=True)),
                        ("last_synced", models.DateTimeField(blank=True, null=True)),
                        ("annotation_count", models.PositiveIntegerField(default=0)),
                        ("skipped_count", models.PositiveIntegerField(default=0)),
                        ("last_error", models.TextField(blank=True)),
                    ],
                    options={
                        "verbose_name": "EcoTaxa project",
                        "ordering": ["project_id"],
                        "db_table": "ifcb_datasets_ecotaxaproject",
                    },
                ),
                migrations.CreateModel(
                    name="EcotaxaTaxon",
                    fields=[
                        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                        ("taxon_id", models.PositiveIntegerField(unique=True)),
                        ("name", models.CharField(max_length=200)),
                        ("display_name", models.CharField(blank=True, max_length=200)),
                        ("lineage", django.contrib.postgres.fields.ArrayField(base_field=models.CharField(max_length=200), blank=True, default=list)),
                        ("id_lineage", django.contrib.postgres.fields.ArrayField(base_field=models.PositiveIntegerField(), blank=True, default=list)),
                        ("target_species", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="core.targetspecies")),
                    ],
                    options={
                        "verbose_name": "EcoTaxa category",
                        "verbose_name_plural": "EcoTaxa categories",
                        "ordering": ["name"],
                        "db_table": "ifcb_datasets_ecotaxataxon",
                    },
                ),
            ],
            database_operations=[],
        ),
    ]
