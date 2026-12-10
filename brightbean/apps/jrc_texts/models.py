import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q


class TextDocument(models.Model):
    class Kind(models.TextChoices):
        SCRIPT = "script", "Script"
        CAPTION = "caption", "Caption"
        # P1-B08: the idea worked out in versions before it becomes a script (one per post).
        CONCEPT = "concept", "Concept"

    class Format(models.TextChoices):
        RICH = "rich", "Rich text"
        PLAIN = "plain", "Plain text"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey("workspaces.Workspace", on_delete=models.CASCADE, related_name="jrc_texts")
    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="jrc_texts")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    # Reject deleting a channel copy alone; deleting the whole Post may still
    # collect both the copy and its document (unlike PROTECT).
    platform_post = models.ForeignKey(
        "composer.PlatformPost", on_delete=models.RESTRICT, null=True, blank=True, related_name="jrc_texts"
    )
    format = models.CharField(max_length=10, choices=Format.choices, default=Format.RICH)
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.post_id and self.workspace_id != self.post.workspace_id:
            raise ValidationError({"workspace": "The text must belong to the post's workspace."})
        if self.platform_post_id and self.platform_post.post_id != self.post_id:
            raise ValidationError({"platform_post": "The channel variant must belong to this post."})

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["post", "kind"], condition=Q(kind="script"), name="jrc_text_one_script"),
            models.UniqueConstraint(fields=["post", "kind"], condition=Q(kind="concept"), name="jrc_text_one_concept"),
            models.UniqueConstraint(fields=["platform_post"], condition=Q(kind="caption"), name="jrc_text_one_caption"),
            models.CheckConstraint(
                condition=(
                    Q(kind__in=["script", "concept"], platform_post__isnull=True)
                    | Q(kind="caption", platform_post__isnull=False)
                ),
                name="jrc_text_document_kind",
            ),
            models.CheckConstraint(condition=Q(format__in=["rich", "plain"]), name="jrc_text_document_format"),
        ]


class ActiveTextVersions(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(trashed_at__isnull=True)


class TextVersion(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        FINAL = "final", "Saved"

    class Source(models.TextChoices):
        EDITOR = "editor", "Editor"
        API = "api", "API"
        MCP = "mcp", "MCP"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(TextDocument, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    state = models.CharField(max_length=10, choices=State.choices, default=State.DRAFT)
    content = models.JSONField()
    # Rich documents: Markdown for the API and MCP ("<" is "&lt;"), plain documents: the text itself.
    # Show people jrc_texts.content.content_to_plain_text(content), never ``text`` of a rich document (P1-B30).
    text = models.TextField(blank=True)
    char_count = models.PositiveIntegerField(null=True, blank=True)
    based_on = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True, related_name="successors")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.EDITOR)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="jrc_text_versions"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    finalized_at = models.DateTimeField(null=True, blank=True)
    draft_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="jrc_text_drafts"
    )
    draft_heartbeat_at = models.DateTimeField(null=True, blank=True)
    # Optimistic lock for autosave/save from two tabs sharing the same draft ID.
    revision = models.PositiveIntegerField(default=0)
    # P2-B08: automatic saving. The browser that wrote the version (its own random ID) and the time of
    # its last edit: the same person on the same device keeps writing into it for 15 minutes
    # (``services.AMEND_WINDOW``); versions saved any other way have no device and stay closed.
    device = models.CharField(max_length=64, blank=True, default="")
    edited_at = models.DateTimeField(null=True, blank=True)
    # Versions saved before free headings can still have implicit format sections.
    legacy_output_headings = models.BooleanField(default=False)

    trashed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    objects = ActiveTextVersions()
    all_objects = models.Manager()

    @property
    def name(self):
        return getattr(getattr(self, "label", None), "name", "")

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["document", "number"], name="jrc_text_version_number"),
            models.UniqueConstraint(fields=["document"], condition=Q(state="draft"), name="jrc_text_one_draft"),
            models.CheckConstraint(condition=Q(number__gte=1), name="jrc_text_positive_number"),
            models.CheckConstraint(
                condition=Q(state="draft", finalized_at__isnull=True) | Q(state="final", finalized_at__isnull=False),
                name="jrc_text_version_state",
            ),
            models.CheckConstraint(condition=Q(source__in=["editor", "api", "mcp"]), name="jrc_text_version_source"),
        ]


class TextVersionLabel(models.Model):
    """Mutable metadata, separate from the immutable saved text."""

    version = models.OneToOneField(TextVersion, on_delete=models.CASCADE, related_name="label")
    name = models.CharField(max_length=100, blank=True, default="")


class TextVersionNameChange(models.Model):
    version = models.ForeignKey(TextVersion, on_delete=models.CASCADE, related_name="name_changes")
    old_name = models.CharField(max_length=100, blank=True)
    new_name = models.CharField(max_length=100, blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class TextVersionEvent(models.Model):
    """Durable history, including after a version is permanently removed."""

    post = models.ForeignKey("composer.Post", on_delete=models.CASCADE, related_name="text_version_events")
    document = models.ForeignKey(TextDocument, on_delete=models.CASCADE, related_name="events")
    version = models.ForeignKey(TextVersion, on_delete=models.SET_NULL, null=True)
    number = models.PositiveIntegerField()
    kind = models.CharField(max_length=10)
    output_label = models.CharField(max_length=255, blank=True)
    action = models.CharField(max_length=20)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class WorkspaceTextColors(models.Model):
    """P2-B50/P2-B64: custom editor colors shared by everyone in one workspace.

    ``colors`` holds up to ``SLOTS`` lowercase ``#rrggbb`` values by slot position. A new color takes the
    first free slot; once all are used it replaces the oldest one (``cursor`` walks the slots in turn),
    so the other colors keep their positions.
    """

    SLOTS = 8

    workspace = models.OneToOneField("workspaces.Workspace", on_delete=models.CASCADE, related_name="jrc_text_colors")
    colors = models.JSONField(default=list)
    cursor = models.PositiveSmallIntegerField(default=0)
    highlight_colors = models.JSONField(default=list)
    highlight_cursor = models.PositiveSmallIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
