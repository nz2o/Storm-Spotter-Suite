import os

from celery import Celery
from celery.signals import after_setup_logger, after_setup_task_logger, task_prerun

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "spotter.settings.public")

app = Celery("spotter")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@after_setup_logger.connect
@after_setup_task_logger.connect
def _keep_error_log(logger=None, **kwargs):
    """Celery replaces the root logger's handlers: put the Status error log back."""
    from apps.core import errorlog

    errorlog.attach(logger)


@task_prerun.connect
def _site_settings(**kwargs):
    """Config → Site settings changes (apps.core.conf): cheap unless something changed."""
    from apps.core import conf

    conf.load()
