from celery import shared_task


@shared_task(time_limit=3600, soft_time_limit=3500)
def sync_ecotaxa(project_id=None):
    # copy the classified objects of the active EcoTaxa projects to the database
    from .sync import sync_projects

    return sync_projects(project_id)
