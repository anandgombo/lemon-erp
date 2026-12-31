import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "lemons_erp.settings")

app = Celery("lemons_erp")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
