# EcotaxaProject and EcotaxaTaxon moved to the ecotaxa app, see its 0001 migration.
# Only removes them from this app's state, the tables are kept.
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("ifcb_datasets", "0027_ecotaxa"),
        ("ecotaxa", "0001_move_ecotaxa_models"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name="EcotaxaTaxon"),
                migrations.DeleteModel(name="EcotaxaProject"),
            ],
            database_operations=[],
        ),
    ]
