from django.core.management.base import BaseCommand
from django.db.models import Q

from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_thumbnails.services import prepare_missing_previews


class Command(BaseCommand):
    help = "Generate missing previews (480 px and 1600 px) for existing channel thumbnails."

    def handle(self, *args, **options):
        # Trashed versions too: a restored version must not fall back to rendering on request.
        queryset = ChannelThumbnail.all_objects.filter(Q(small_image="") | Q(preview_image="")).order_by(
            "created_at", "pk"
        )
        total = queryset.count()
        created = 0
        failed = 0
        self.stdout.write(f"Generating previews for {total} thumbnail(s)...")
        for pk in queryset.values_list("pk", flat=True).iterator():
            try:
                created += prepare_missing_previews(pk)
            except Exception as exc:  # Keep processing other versions; report corrupt or missing source files.
                failed += 1
                self.stderr.write(f"Could not create preview for {pk}: {exc}")
        self.stdout.write(self.style.SUCCESS(f"Created previews for {created} thumbnail(s); {failed} failed."))
