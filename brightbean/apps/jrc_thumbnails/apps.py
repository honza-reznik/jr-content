# JR Content: přidáno 2026-11-04 (blok P1-B10), AGPL-3.0.
from django.apps import AppConfig


class JrcThumbnailsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.jrc_thumbnails"
    verbose_name = "JR Content channel thumbnails"

    def ready(self):
        # django-background-tasks imports '<INSTALLED_APPS entry>.tasks' and cannot discover an
        # entry naming an AppConfig class; without this the worker never runs the preview task.
        from . import signals, tasks  # noqa: F401
