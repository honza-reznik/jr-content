# JR Content: přidáno 2026-11-29 (blok P2-B48, JRC-91), AGPL-3.0.
"""The content's proposed date becomes its Target date, no longer inherited by its outputs.

Before P2-B48 an output without its own date showed the content's ``proposed_publish_at`` (and the
calendar placed it there). This migration gives each such output that date as its own proposed date,
so nothing moves in the calendar, on the board or in Publish. The content keeps the value as its
Target date. Outputs in Trash get it too: restored, they come back on the date they had.

Reversal needs no data step: the old code reads an output's own date before the content's, and the
copied dates equal the content's date.
"""

from django.db import migrations
from django.db.models import OuterRef, Subquery


def give_outputs_their_dates(apps, schema_editor):
    alias = schema_editor.connection.alias
    Post = apps.get_model("composer", "Post")
    PlatformPost = apps.get_model("composer", "PlatformPost")
    target = Post._base_manager.using(alias).filter(pk=OuterRef("post_id")).values("proposed_publish_at")[:1]
    PlatformPost._base_manager.using(alias).filter(
        scheduled_at__isnull=True,
        proposed_publish_at__isnull=True,
        post__scheduled_at__isnull=True,
        post__proposed_publish_at__isnull=False,
    ).exclude(status__in=("published", "publishing")).update(proposed_publish_at=Subquery(target))


class Migration(migrations.Migration):
    dependencies = [
        ("composer", "0029_remove_platformpost_uniq_pp_post_account_format_and_more"),
    ]

    operations = [
        migrations.RunPython(give_outputs_their_dates, migrations.RunPython.noop),
    ]
