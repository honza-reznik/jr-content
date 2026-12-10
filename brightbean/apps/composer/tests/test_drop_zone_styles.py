import re
from pathlib import Path

from django.test import SimpleTestCase

TEMPLATES = Path(__file__).resolve().parents[3] / "templates" / "composer"


class SharedDropZoneStyleTests(SimpleTestCase):
    def test_youtube_thumbnail_drop_zone_uses_shared_transparent_style(self):
        template = (TEMPLATES / "compose.html").read_text()
        match = re.search(
            r'<div(?=[^>]*@drop\.prevent="handleThumbnailDrop\(accId, \$event\))[^>]*>',
            template,
        )

        self.assertIsNotNone(match)
        tag = match.group(0)
        self.assertIn("jrc-drop-zone", tag)
        self.assertIn("dragover", tag)
        self.assertNotRegex(tag, r"(?:^|\s)bg-(?:stone|orange)-")

    def test_csv_drop_zone_uses_shared_transparent_style(self):
        template = (TEMPLATES / "csv_import.html").read_text()
        match = re.search(r'<div(?=[^>]*@drop\.prevent="dragging = false)[^>]*>', template)

        self.assertIsNotNone(match)
        tag = match.group(0)
        self.assertIn("jrc-drop-zone", tag)
        self.assertIn("drag-over", tag)
        self.assertNotRegex(tag, r"(?:^|\s)bg-(?:stone|orange)-")
