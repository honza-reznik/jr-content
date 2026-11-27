# Merge of P2-B28 (image_version) and P2-B29 (thumbnail_version) in P2-INT6.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def preserve_thumbnail_context(apps, schema_editor):
    # On rollback keep the conversation and its privacy, with a human-readable version label.
    comment_model = apps.get_model("approvals", "PostComment")
    for comment in (
        comment_model.objects.using(schema_editor.connection.alias)
        .filter(thumbnail_version__isnull=False)
        .select_related("thumbnail_version")
    ):
        comment.body = f"[Thumbnail V{comment.thumbnail_version.number}]\n{comment.body}"
        comment.save(update_fields=["body"])


class Migration(migrations.Migration):
    dependencies = [
        ("approvals", "0009_postcomment_image_version_and_more"),
        ("composer", "0026_platformpost_trashed_at"),
        ("jrc_production", "0010_shotlistversion"),
        ("jrc_texts", "0006_autosave_versions"),
        ("jrc_thumbnails", "0003_alter_channelthumbnail_options_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="postcomment",
            name="comment_one_version_type",
        ),
        migrations.AddField(
            model_name="postcomment",
            name="thumbnail_version",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="comments",
                to="jrc_thumbnails.channelthumbnail",
            ),
        ),
        migrations.AddConstraint(
            model_name="postcomment",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("image_version__isnull", True), ("shotlist_version__isnull", True), ("thumbnail_version__isnull", True)
                    ),
                    models.Q(
                        ("image_version__isnull", True), ("text_version__isnull", True), ("thumbnail_version__isnull", True)
                    ),
                    models.Q(
                        ("shotlist_version__isnull", True), ("text_version__isnull", True), ("thumbnail_version__isnull", True)
                    ),
                    models.Q(("image_version__isnull", True), ("shotlist_version__isnull", True), ("text_version__isnull", True)),
                    _connector="OR",
                ),
                name="comment_one_version_type",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, preserve_thumbnail_context),
    ]
