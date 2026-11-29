from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_thumbnails.services import generate_previews, store_previews

FIELDS = ("small_image", "preview_image")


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
        for pk in list(queryset.values_list("pk", flat=True)):
            try:
                with transaction.atomic():
                    # Locked like the preview view, so a request meanwhile does not store a second copy.
                    thumbnail = ChannelThumbnail.all_objects.select_for_update().get(pk=pk)
                    missing = [field for field in FIELDS if not getattr(thumbnail, field)]
                    if missing:
                        store_previews(thumbnail, generate_previews(thumbnail, missing))
            except Exception as exc:  # Keep processing other versions; report corrupt or missing source files.
                failed += 1
                self.stderr.write(f"Could not create preview for {pk}: {exc}")
            else:
                created += 1
        self.stdout.write(self.style.SUCCESS(f"Created previews for {created} thumbnail(s); {failed} failed."))
