"""P2-B29: legacy versions and files survive both directions of schema migration."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_thumbnail_migration_roundtrip_keeps_legacy_versions_and_comment_context(post, variant, user):
    old = [
        ("jrc_thumbnails", "0002_channelthumbnail_small_image"),
        ("approvals", "0007_approvalaction_on_behalf_of_client"),
    ]
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(old)
        apps = executor.loader.project_state(old).apps
        thumbnail_model = apps.get_model("jrc_thumbnails", "ChannelThumbnail")
        legacy = thumbnail_model.objects.create(
            post_id=post.pk,
            platform_post_id=variant.pk,
            number=1,
            image="jrc_thumbnails/legacy.png",
            small_image="jrc_thumbnails/legacy-small.jpg",
            content_type="image/png",
            size=80,
            width=32,
            height=24,
            uploaded_by_id=user.pk,
        )
        MigrationExecutor(connection).migrate(latest)
        apps = MigrationExecutor(connection).loader.project_state(latest).apps
        thumbnail_model = apps.get_model("jrc_thumbnails", "ChannelThumbnail")
        version = thumbnail_model.objects.get(pk=legacy.pk)
        assert version.number == 1 and version.trashed_at is None
        assert version.image.name == "jrc_thumbnails/legacy.png"
        assert version.small_image.name == "jrc_thumbnails/legacy-small.jpg"
        comment = apps.get_model("approvals", "PostComment").objects.create(
            post_id=post.pk,
            author_id=user.pk,
            thumbnail_version_id=version.pk,
            body="Keep the version context",
            visibility="internal",
        )
        MigrationExecutor(connection).migrate(old)
        apps = MigrationExecutor(connection).loader.project_state(old).apps
        rolled = apps.get_model("jrc_thumbnails", "ChannelThumbnail").objects.get(pk=legacy.pk)
        assert rolled.number == 1 and rolled.image.name == "jrc_thumbnails/legacy.png"
        note = apps.get_model("approvals", "PostComment").objects.get(pk=comment.pk)
        assert note.body == "[Thumbnail V1]\nKeep the version context"
        assert note.visibility == "internal"
        MigrationExecutor(connection).migrate(latest)
        apps = MigrationExecutor(connection).loader.project_state(latest).apps
        assert apps.get_model("jrc_thumbnails", "ChannelThumbnail").objects.get(pk=legacy.pk).number == 1
    finally:
        MigrationExecutor(connection).migrate(latest)
