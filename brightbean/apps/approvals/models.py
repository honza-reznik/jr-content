"""Approval workflow models (F-2.2).

Models:
    ApprovalAction - Audit trail of approval decisions on a post.
    PostComment - Threaded comments with internal/external visibility.
    ApprovalReminder - Tracks reminder state per post per stage.
"""

import uuid

from django.conf import settings
from django.db import models


class ApprovalAction(models.Model):
    """Audit trail entry for an approval workflow action on a post."""

    class ActionType(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        APPROVED = "approved", "Approved"
        CHANGES_REQUESTED = "changes_requested", "Changes Requested"
        REJECTED = "rejected", "Rejected"
        RESUBMITTED = "resubmitted", "Resubmitted"
        HELD = "held", "Hold Requested"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey(
        "composer.Post",
        on_delete=models.CASCADE,
        related_name="approval_actions",
    )
    # Optional pointer to the specific PlatformPost the action targeted. Null
    # means the action was bundled at the Post level (all platforms at once).
    platform_post = models.ForeignKey(
        "composer.PlatformPost",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="approval_actions",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approval_actions",
    )
    action = models.CharField(max_length=20, choices=ActionType.choices)
    comment = models.TextField(blank=True, default="")
    actor_role = models.CharField(max_length=20, blank=True, default="")
    note_visibility = models.CharField(
        max_length=10, choices=[("internal", "Internal"), ("external", "External")], default="internal"
    )
    # P2-B30 (JRC-52): an organization owner/admin approved the client's step in the client's place.
    on_behalf_of_client = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "approvals_approval_action"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["post", "-created_at"], name="idx_approval_post_date"),
        ]

    def __str__(self):
        return f"{self.get_action_display()} by {self.user} on {self.post_id}"

    def summary(self):
        """One line for history and notifications: "Approved by Jana on behalf of the client" (P2-B30)."""
        actor = (self.user.display_name or self.user.email) if self.user else "System"
        text = f"{self.get_action_display()} by {actor}"
        if self.on_behalf_of_client:
            text += " on behalf of the client"
        return text


class PostComment(models.Model):
    """Threaded comment on a post with internal/external visibility."""

    class Visibility(models.TextChoices):
        INTERNAL = "internal", "Internal"
        EXTERNAL = "external", "External"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey(
        "composer.Post",
        on_delete=models.CASCADE,
        related_name="comments",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="post_comments",
    )
    parent_comment = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="replies",
    )
    # Without a version this is general Discussion; otherwise the version identifies the section/output.
    text_version = models.ForeignKey(
        "jrc_texts.TextVersion", on_delete=models.RESTRICT, null=True, blank=True, related_name="comments"
    )
    shotlist_version = models.ForeignKey(
        "jrc_production.ShotlistVersion", on_delete=models.RESTRICT, null=True, blank=True, related_name="comments"
    )
    image_version = models.ForeignKey(
        "jrc_video.ImageVersion", on_delete=models.CASCADE, null=True, blank=True, related_name="comments"
    )
    thumbnail_version = models.ForeignKey(
        "jrc_thumbnails.ChannelThumbnail", on_delete=models.CASCADE, null=True, blank=True, related_name="comments"
    )
    body = models.TextField()
    visibility = models.CharField(
        max_length=10,
        choices=Visibility.choices,
        default=Visibility.INTERNAL,
    )
    is_resolved = models.BooleanField(default=False)
    attachment = models.ImageField(
        upload_to="comment_attachments/%Y/%m/",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "approvals_post_comment"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(shotlist_version__isnull=True, image_version__isnull=True, thumbnail_version__isnull=True)
                    | models.Q(text_version__isnull=True, image_version__isnull=True, thumbnail_version__isnull=True)
                    | models.Q(text_version__isnull=True, shotlist_version__isnull=True, thumbnail_version__isnull=True)
                    | models.Q(text_version__isnull=True, shotlist_version__isnull=True, image_version__isnull=True)
                ),
                name="comment_one_version_type",
            ),
        ]
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["post", "created_at"], name="idx_comment_post_date"),
            models.Index(fields=["post", "visibility"], name="idx_comment_post_vis"),
        ]

    def __str__(self):
        prefix = "[deleted] " if self.deleted_at else ""
        return f"{prefix}Comment by {self.author} on {self.post_id}"

    @property
    def version_label(self):
        if self.image_version_id:
            return f"Image · V{self.image_version.number}"
        if self.text_version_id:
            return f"{self.text_version.document.kind.title()} · V{self.text_version.number}"
        if self.shotlist_version_id:
            return f"Shotlist · V{self.shotlist_version.number}"
        if self.thumbnail_version_id:
            return f"Thumbnail · V{self.thumbnail_version.number}"
        return ""

    @property
    def is_deleted(self):
        return self.deleted_at is not None


class ApprovalReminder(models.Model):
    """Tracks reminder count per post per approval stage."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    post = models.ForeignKey(
        "composer.Post",
        on_delete=models.CASCADE,
        related_name="approval_reminders",
    )
    stage = models.CharField(max_length=20)
    reminder_count = models.PositiveIntegerField(default=0)
    last_reminder_at = models.DateTimeField(null=True, blank=True)
    escalated = models.BooleanField(default=False)

    class Meta:
        db_table = "approvals_approval_reminder"
        unique_together = [("post", "stage")]

    def __str__(self):
        return f"Reminder({self.stage}, count={self.reminder_count}) for {self.post_id}"
