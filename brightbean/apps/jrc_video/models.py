import uuid

from django.conf import settings
from django.db import models


class VideoProject(models.Model):
    workspace = models.OneToOneField("workspaces.Workspace", on_delete=models.CASCADE, primary_key=True)
    ff_project_id = models.UUIDField(unique=True)
    synced_at = models.DateTimeField()


class ContentUpload(models.Model):
    """Receipt shared by the pages that can take over one browser upload."""

    job_id = models.UUIDField()
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE)
    video = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    cancelled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["post", "user", "job_id"], name="jrc_content_upload_job"),
        ]


class VideoAccount(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    ff_user_id = models.UUIDField(unique=True)
    synced_at = models.DateTimeField()


class VideoSyncRequest(models.Model):
    """Durable retry marker; contains neither credentials nor remote response bodies."""

    workspace = models.OneToOneField("workspaces.Workspace", on_delete=models.CASCADE, primary_key=True)
    requested_at = models.DateTimeField(auto_now=True)
    last_error = models.CharField(max_length=255, blank=True)


class VideoAccountSyncRequest(models.Model):
    """Retry marker for an account outside any workspace sync (e.g. blocked without memberships)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    requested_at = models.DateTimeField(auto_now=True)
    last_error = models.CharField(max_length=255, blank=True)


class VideoAccountRevocation(models.Model):
    """Deletion retry independent of the user FK, so it survives the cascade."""

    source_user_id = models.UUIDField(primary_key=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    last_error = models.CharField(max_length=255, blank=True)


class VideoSessionRevocation(models.Model):
    """Sign-out whose FreeFrame token revocation still has to be done (P2-B02).

    The application sign-out always completes; when FreeFrame cannot be reached the
    revocation waits here and the worker repeats it through the service account.
    No user FK, so it also survives deleting the user; no credentials are stored.
    """

    source_user_id = models.UUIDField(primary_key=True)
    requested_at = models.DateTimeField(auto_now=True)
    last_error = models.CharField(max_length=255, blank=True)


class ActiveVideoManager(models.Manager):
    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .exclude(
                pk__in=ContentItem.objects.filter(trashed_at__isnull=False, video__isnull=False).values("video_id")
            )
        )


class VideoAsset(models.Model):
    """One independently versioned FreeFrame video item of an output."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    platform_post = models.ForeignKey("composer.PlatformPost", on_delete=models.CASCADE, related_name="jrc_videos")
    ff_asset_id = models.UUIDField(unique=True)
    # FreeFrame keeps this upload private until Brightbean confirms creation.
    draft_release_pending = models.BooleanField(default=False)
    # A card that has held content survives even after all its versions are purged.
    keep_when_empty = models.BooleanField(default=False)
    final_version = models.ForeignKey(
        "VideoVersion", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # F5-B08: who marked it and when ("Final for publishing"); not in the ADR table.
    final_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    final_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = ActiveVideoManager()
    all_objects = models.Manager()

    class Meta:
        base_manager_name = "all_objects"


class ActiveMediaVersionManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(trashed_at__isnull=True)


class MediaVersion(models.Model):
    name = models.CharField(max_length=120, blank=True, default="")
    trashed_at = models.DateTimeField(null=True, blank=True)
    trashed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    made_latest_at = models.DateTimeField(null=True, blank=True)
    objects = ActiveMediaVersionManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True
        base_manager_name = "all_objects"


class VideoVersion(MediaVersion):
    """v1, v2 ... of a channel video. FreeFrame is the source of truth; this is a copy."""

    class Status(models.TextChoices):
        UPLOADING = "uploading", "Waiting for upload"
        PROCESSING = "processing", "Converting"
        READY = "ready", "Ready"
        FAILED = "failed", "Error"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    video = models.ForeignKey(VideoAsset, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    ff_version_id = models.UUIDField(unique=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.UPLOADING)
    duration_s = models.FloatField(null=True, blank=True)
    fps = models.FloatField(null=True, blank=True)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    # Added by F5-B05 for the "continue upload" prompt (not in the ADR table).
    original_filename = models.CharField(max_length=255, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    # P2-B15: a version used for another output shares the source's stored file in FreeFrame
    # (no copy, no second conversion); ``uploaded_by``/``uploaded_at`` then mean who added it and when.
    copied_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies")
    # Name of the source at the time ("v2 · YouTube · Video · Ella"); stays when the source goes.
    copied_from_label = models.CharField(max_length=300, blank=True)
    # None: comments not kept; a number: how many FreeFrame comments were copied.
    comments_copied = models.PositiveIntegerField(null=True, blank=True)
    transcript = models.FileField(upload_to="jrc_video_transcripts/", max_length=255, blank=True)
    transcript_filename = models.CharField(max_length=200, blank=True)
    trashed_as_final = models.BooleanField(default=False)

    class Meta(MediaVersion.Meta):
        constraints = [models.UniqueConstraint(fields=["video", "number"], name="jrc_video_version_number_uniq")]
        ordering = ["-number"]


class VideoActivity(models.Model):
    """Keep every final decision, including removals, for the shared History."""

    class Action(models.TextChoices):
        FINAL = "final", "Marked video as final"
        UNFINAL = "unfinal", "Removed final video mark"

    version = models.ForeignKey(VideoVersion, on_delete=models.CASCADE)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=10, choices=Action.choices)
    created_at = models.DateTimeField(auto_now_add=True)


class VideoCommentReceipt(models.Model):
    """Idempotency marker: retries must never duplicate a notification."""

    comment_id = models.UUIDField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ContentItem(models.Model):
    """One ordered carousel item. Video history remains authoritative in FreeFrame."""

    class Kind(models.TextChoices):
        VIDEO = "video", "Video"
        IMAGE = "image", "Image"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    platform_post = models.ForeignKey("composer.PlatformPost", on_delete=models.CASCADE, related_name="content_items")
    kind = models.CharField(max_length=5, choices=Kind.choices)
    position = models.PositiveIntegerField(default=0)
    name = models.CharField(max_length=120, blank=True, default="")
    video = models.OneToOneField(
        VideoAsset, null=True, blank=True, on_delete=models.CASCADE, related_name="content_item"
    )
    final_image = models.ForeignKey("ImageVersion", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    trashed_at = models.DateTimeField(null=True, blank=True)
    trashed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        from django.core.exceptions import ValidationError

        super().clean()
        if self.video_id and self.video.platform_post_id != self.platform_post_id:
            raise ValidationError("The video must belong to this output.")
        if self.final_image_id and self.final_image.item_id != self.pk:
            raise ValidationError("The final image must belong to this item.")

    class Meta:
        ordering = ["position", "created_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(kind="video", video__isnull=False, final_image__isnull=True)
                    | models.Q(kind="image", video__isnull=True)
                ),
                name="jrc_content_item_kind",
            )
        ]


def image_path(instance, filename):
    return f"jrc_content_images/{instance.item.platform_post.post.workspace_id}/{instance.item_id}/{instance.pk}/{filename}"


class ImageVersion(MediaVersion):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="image_versions")
    number = models.PositiveIntegerField()
    image = models.FileField(upload_to=image_path, max_length=255)
    small_image = models.FileField(upload_to=image_path, max_length=255, blank=True)
    preview_image = models.FileField(upload_to=image_path, max_length=255, blank=True, default="")
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=20)
    size = models.PositiveBigIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(MediaVersion.Meta):
        ordering = ["-number"]
        constraints = [models.UniqueConstraint(fields=["item", "number"], name="jrc_image_version_number")]


class VideoVersionDeletionRequest(models.Model):
    """Retry marker for deleting a FreeFrame version after permanent removal from JR Content."""

    ff_version_id = models.UUIDField(primary_key=True)
    ff_asset_id = models.UUIDField()
