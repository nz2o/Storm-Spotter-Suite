from django.apps import AppConfig


class ReportsConfig(AppConfig):
    name = "apps.reports"
    label = "reports"

    def ready(self):
        from django.db.models.signals import post_delete

        from . import photos
        from .models import ReportPhoto

        post_delete.connect(photos.photo_deleted, sender=ReportPhoto, dispatch_uid="photo-files")
