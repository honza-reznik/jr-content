import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class ProductionStage(models.TextChoices):
    IDEA = "idea", "Idea"
    SCRIPT = "script", "Script"
    SHOOTING = "shooting", "Shooting"
    EDITING = "editing", "Editing"


class PipelineStage(models.TextChoices):
    IDEA = "idea", "Idea"
    SCRIPT = "script", "Script"
    SHOOTING = "shooting", "Shooting"
    EDITING = "editing", "Editing"
    REVIEW = "review", "Review"
    APPROVED = "approved", "Approved"
    READY = "ready", "Ready to publish"
    PUBLISHED = "published", "Published (manually)"


class BoardPreset(models.Model):
    """A workspace's shared board view, or a private view owned by one member."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("workspaces.Workspace", on_delete=models.CASCADE, related_name="+")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, related_name="+")
    name = models.CharField(max_length=80)
    filters = models.JSONField(default=dict)
    properties = models.JSONField(default=list)
    is_default = models.BooleanField(default=False)
    is_builtin = models.BooleanField(default=False)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(is_builtin=False) | models.Q(owner__isnull=False, is_default=True),
                name="jrc_board_builtin_personal_default",
            ),
            models.UniqueConstraint(
                fields=["workspace"],
                condition=models.Q(is_default=True, owner__isnull=True),
                name="jrc_board_shared_default",
            ),
            models.UniqueConstraint(
                fields=["workspace", "owner"],
                condition=models.Q(is_default=True, owner__isnull=False),
                name="jrc_board_personal_default",
            ),
        ]


class BoardPropertyPreference(models.Model):
    """A member's property selection for the built-in board or a shared view."""

    workspace = models.ForeignKey("workspaces.Workspace", on_delete=models.CASCADE)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    preset = models.ForeignKey(BoardPreset, on_delete=models.CASCADE, null=True, blank=True)
    properties = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "owner", "preset"],
                nulls_distinct=False,
                name="jrc_board_property_preference",
            ),
        ]


class PostProduction(models.Model):
    """Only production is stored here; editorial status belongs to Brightbean."""

    post = models.OneToOneField(
        "composer.Post",
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="jrc_production",
    )
    stage = models.CharField(max_length=20, choices=ProductionStage.choices, default=ProductionStage.IDEA)
    stage_changed_at = models.DateTimeField(default=timezone.now)
    stage_changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    # P2-B51 (JRC-66): started by opening a section of the New content page, not confirmed with
    # "Create content" yet; "Cancel" archives it in Trash.
    pending_creation = models.BooleanField(default=False)
    pending_stage = models.CharField(max_length=20, choices=PipelineStage.choices, blank=True, default="")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(stage__in=ProductionStage.values), name="jrc_production_stage_valid"
            ),
        ]


class StageChange(models.Model):
    """Production history; Brightbean's ApprovalAction remains the approval log."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_stage_changes")
    from_stage = models.CharField(max_length=20, choices=PipelineStage.choices)
    to_stage = models.CharField(max_length=20, choices=PipelineStage.choices)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    note = models.TextField(blank=True, default="")
    actor_role = models.CharField(max_length=20, blank=True, default="")
    note_visibility = models.CharField(
        max_length=10, choices=[("internal", "Internal"), ("external", "External")], default="internal"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["post", "created_at"], name="jrc_stage_post_created_idx")]


class ShotlistItem(models.Model):
    """One line of the content's shotlist: a shot or asset to produce (P1-B09)."""

    class Kind(models.TextChoices):
        ITEM = "item", "Item"
        # Every content has exactly one; it is checked off by hand and cannot be deleted.
        THUMBNAIL = "thumbnail", "Thumbnail photo"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_shotlist_items")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.ITEM)
    text = models.CharField(max_length=300)
    note = models.TextField(blank=True, default="", max_length=1000)
    is_done = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)
    output_format = models.CharField(max_length=40, blank=True, default="")
    platform_post = models.ForeignKey("composer.PlatformPost", on_delete=models.CASCADE, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["position", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["post"],
                condition=models.Q(kind="thumbnail"),
                name="jrc_shotlist_one_thumbnail_per_post",
            ),
            models.CheckConstraint(condition=models.Q(kind__in=["item", "thumbnail"]), name="jrc_shotlist_kind_valid"),
        ]
        indexes = [models.Index(fields=["post", "position"], name="jrc_shotlist_post_pos_idx")]


class ShotlistChange(models.Model):
    """Shotlist history for the History tab. Keeps the text, so deleted items stay readable."""

    class Action(models.TextChoices):
        ADDED = "added", "Added"
        DONE = "done", "Checked off"
        UNDONE = "undone", "Unchecked"
        DELETED = "deleted", "Removed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_shotlist_changes")
    # No foreign key: the history row must outlive a deleted item.
    item_id = models.UUIDField(null=True, blank=True)
    item_text = models.CharField(max_length=300)
    action = models.CharField(max_length=20, choices=Action.choices)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["post", "created_at"], name="jrc_shotlist_chg_post_idx")]


class ManualPublication(models.Model):
    platform_post = models.OneToOneField(
        "composer.PlatformPost", on_delete=models.CASCADE, related_name="jrc_publication"
    )
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    published_at = models.DateTimeField()
    post_url = models.URLField(max_length=2000, blank=True, default="")


class ContentRename(models.Model):
    """Rename history for the History tab (P1-B38). Keeps both names, so it stays readable later."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_renames")
    old_title = models.CharField(max_length=255, blank=True, default="")
    new_title = models.CharField(max_length=255)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["post", "created_at"], name="jrc_rename_post_idx")]


class CarouselOrderChange(models.Model):
    """Keep the output label and order even if the output is later removed."""

    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_carousel_order_changes")
    output_label = models.TextField()
    previous_positions = models.JSONField()
    review_notice = models.TextField(blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ContentCategoryChange(models.Model):
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_category_changes")
    old_name = models.CharField(max_length=100, blank=True)
    new_name = models.CharField(max_length=100, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ContentProposalChange(models.Model):
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_proposal_changes")
    old_at = models.DateTimeField(null=True, blank=True)
    new_at = models.DateTimeField(null=True, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class VideoDeletionRequest(models.Model):
    """Remote cleanup survives permanently deleting the content and its local video mapping."""

    ff_asset_id = models.UUIDField(primary_key=True)
    requested_at = models.DateTimeField(auto_now_add=True)
    last_error = models.CharField(max_length=255, blank=True)


class ShotlistVersion(models.Model):
    """Immutable shotlist snapshot, used by version comments."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="shotlist_versions")
    output_format = models.CharField(max_length=40, blank=True, default="")
    platform_post = models.ForeignKey("composer.PlatformPost", on_delete=models.CASCADE, null=True, blank=True)
    number = models.PositiveIntegerField()
    content = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["platform_post", "number"], name="shotlist_output_version_number"),
            models.UniqueConstraint(
                fields=["post", "output_format", "number"],
                condition=models.Q(platform_post__isnull=True),
                name="shotlist_legacy_version_number",
            ),
        ]
