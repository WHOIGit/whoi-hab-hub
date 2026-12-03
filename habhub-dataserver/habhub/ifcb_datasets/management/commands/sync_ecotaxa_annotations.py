from django.core.management.base import BaseCommand

from habhub.ifcb_datasets.ecotaxa import sync_projects
from habhub.ifcb_datasets.models import EcotaxaProject


class Command(BaseCommand):
    help = (
        "Copy the validated and dubious annotations of the active EcoTaxa projects to the "
        "ecotaxa-annotations Opensearch index. Needs ECOTAXA_USERNAME and ECOTAXA_PASSWORD."
    )

    def add_arguments(self, parser):
        parser.add_argument("--project", type=int, help="Only sync this EcoTaxa project ID")
        parser.add_argument(
            "--add", action="store_true", help="Add the --project to the synced projects if it's new"
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Fetch the annotations and print what would be written, without writing to Opensearch",
        )

    def handle(self, *args, **options):
        project_id = options["project"]
        if options["add"]:
            if project_id is None:
                self.stderr.write("--add needs --project")
                return
            EcotaxaProject.objects.get_or_create(project_id=project_id)

        counts = sync_projects(project_id, dry_run=options["dry_run"])
        if not counts:
            self.stderr.write("No EcoTaxa projects to sync, add one with --project ID --add")
        for synced_id, count in counts.items():
            if count is None:
                error = EcotaxaProject.objects.get(project_id=synced_id).last_error
                self.stderr.write(f"Project {synced_id} failed: {error}")
            elif options["dry_run"]:
                self.stdout.write(f"Project {synced_id} (dry run, nothing written):")
                for key, value in count.items():
                    self.stdout.write(f"  {key}: {value}")
            else:
                self.stdout.write(f"Project {synced_id}: {count} annotations")
