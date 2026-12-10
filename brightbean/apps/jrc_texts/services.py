"""Version operations. All writers lock the document before accessing its drafts.

ConflictError.status_code is the HTTP status for the F4/F9 adapters. No service
implicitly resumes a draft: mutation requires its UUID and revision. Administrators
may discard an orphan, including when starting a new edit from a saved version.
"""

import re
from datetime import timedelta
from typing import NamedTuple

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.approvals.edits import return_edited_to_review, reviewed_content
from apps.composer.managers import is_pending_content
from apps.composer.models import PlatformPost, Post
from apps.composer.output_formats import OutputFormat, channel_format_name
from apps.jrc_production.detail_navigation import channel_enabled, ordered_outputs
from apps.jrc_production.notifications import notify_text_version
from apps.jrc_production.services import content_membership
from apps.members.access import effective_workspace_membership
from apps.members.models import WorkspaceMembership
from apps.members.permissions import can_manage_trash, can_move_to_trash

from .content import assign_output_headings, normalize_content, output_heading_ids, project_output_headings
from .models import TextDocument, TextVersion, TextVersionEvent, WorkspaceTextColors


class ConflictError(Exception):
    status_code = 409


class CaptionSave(tuple):
    """``(version, changed)`` of ``save_caption``; ``returned`` lists the copies the save sent back to
    review (``apps.approvals.edits``, P1-B37), for the notice the caller shows."""

    def __new__(cls, version, changed, returned):
        result = super().__new__(cls, (version, changed))
        result.returned = returned
        return result


def can_edit_text(post, membership):
    permissions = membership.effective_permissions
    return permissions.get("create_posts", False) and (
        post.author_id == membership.user_id or permissions.get("edit_others_posts", False)
    )


def _script_output_icon(account):
    profile = getattr(account, "jrc_channel", None)
    icon = profile.effective_icon if account.platform == "custom" and profile else None
    return {"platform": account.platform, "icon_url": icon.url if icon else ""}


def script_output_sections(post, *, include_trashed=False, include_icons=False):
    return [
        {
            "id": str(output.pk),
            "label": output.output_title + (" (in Trash)" if output.trashed_at else ""),
            "legacyLabels": (
                OutputFormat(output.output_format).label,
                channel_format_name(output.social_account, output.output_format),
            )
            if output.output_format in OutputFormat.values
            else (),
            **(_script_output_icon(output.social_account) if include_icons else {}),
        }
        for output in ordered_outputs(post, include_trashed=include_trashed)
    ]


def _authorize(document, user, *, write=False):
    if is_pending_content(document.post) and document.post.author_id != user.pk:
        raise PermissionDenied("You cannot open this text.")
    if document.post.trashed_at is not None:
        raise PermissionDenied("This content is in Trash. Restore it before opening its texts.")
    if document.platform_post_id and not PlatformPost.objects.filter(pk=document.platform_post_id).exists():
        raise PermissionDenied("This output is in Trash. Restore it before opening its texts.")
    membership = content_membership(document.post.workspace, user)
    if write and document.platform_post_id and not channel_enabled(document.platform_post.social_account):
        raise PermissionDenied("Enable this channel before editing its caption.")
    if write and not can_edit_text(document.post, membership):
        raise PermissionDenied("You cannot edit texts for this post.")
    return membership


def can_recover_orphan(draft, user):
    """Only workspace administrators may remove a draft whose owner has left."""
    if (
        draft.draft_owner_id is not None
        # P2-B30: an organization owner/admin keeps access without a membership row.
        and effective_workspace_membership(draft.draft_owner, draft.document.post.workspace_id) is not None
    ):
        return False
    membership = content_membership(draft.document.post.workspace, user)
    return (
        membership.custom_role_id is None
        and membership.workspace_role
        in {WorkspaceMembership.WorkspaceRole.OWNER, WorkspaceMembership.WorkspaceRole.MANAGER}
    ) or membership.effective_permissions.get("manage_workspace_settings", False)


def _document(document_id, user, *, write=False):
    query = TextDocument.objects.select_related("post__workspace", "platform_post")
    if write:
        post_id = TextDocument.objects.values_list("post_id", flat=True).get(pk=document_id)
        get_object_or_404(Post.objects.select_for_update(), pk=post_id)
        query = query.select_for_update(of=("self",))
    document = query.get(pk=document_id)
    _authorize(document, user, write=write)
    return document


def get_version(version_id, user):
    version = TextVersion.objects.select_related("document__post__workspace").get(pk=version_id)
    _authorize(version.document, user)
    if version.state == TextVersion.State.DRAFT:
        _authorize(version.document, user, write=True)
        if version.draft_owner_id != user.pk:
            raise PermissionDenied("This draft belongs to another editor.")
    return version


def latest_version(document_id, user):
    document = _document(document_id, user)
    return document.versions.filter(state=TextVersion.State.FINAL).order_by("-number").first()


@transaction.atomic
def create_document(
    post_id,
    user,
    *,
    kind="script",
    platform_post_id=None,
    format="rich",
    content=None,
    markdown=None,
    source="editor",
    initial_draft=False,
    output_headings=None,
):
    post = get_object_or_404(Post.objects.select_for_update().select_related("workspace"), pk=post_id)
    # Authorize before validating any channel-specific data.
    probe = TextDocument(post=post)
    _authorize(probe, user, write=True)
    document = TextDocument(
        post=post, workspace=post.workspace, kind=kind, platform_post_id=platform_post_id, format=format
    )
    document.full_clean()
    if source not in TextVersion.Source.values:
        raise ValidationError("Choose a valid version source.")
    normalized, text = normalize_content(content=content, markdown=markdown, plain=format == "plain")
    if output_headings is not None:
        _assign_script_headings(document, normalized, output_headings)
    _validate_output_sections(document, normalized)
    document.save()
    if initial_draft:
        start_draft(document.pk, user, source=source)
        return document
    version = TextVersion.objects.create(
        document=document,
        number=1,
        state=TextVersion.State.FINAL,
        source=source,
        content=normalized,
        text=text,
        created_by=user,
        finalized_at=timezone.now(),
    )
    # A script (or concept, P1-B08) created with real text is a new version for the team (F7-B03).
    # Empty saved texts and the pre-existing copy a caption history starts from
    # do not notify: the actual edit saved on top of that caption is what changes it.
    if kind in (TextDocument.Kind.SCRIPT, TextDocument.Kind.CONCEPT) and text.strip():
        notify_text_version(version, user)
    return document


def plain_text_to_content(text):
    """Editor content (Tiptap JSON) for plain text: a paragraph per block, a hard break per line.

    Typed text is kept as written; nothing in it is read as Markdown.
    """
    paragraphs = []
    for block in re.split(r"\n\s*\n", text.strip()):
        nodes = []
        for index, line in enumerate(block.split("\n")):
            if index:
                nodes.append({"type": "hardBreak"})
            if line:
                nodes.append({"type": "text", "text": line})
        paragraphs.append({"type": "paragraph", "content": nodes} if nodes else {"type": "paragraph"})
    return {"type": "doc", "content": paragraphs}


@transaction.atomic
def create_initial_concept(post, user, text):
    """Version 1 of the Concept from the description typed while creating the content (P2-B03).

    Part of creating the content, not an edit of it: ``create_content`` has already checked that
    ``user`` may create content for this client (a client may, without the text-editing right) and
    calls this for the content it has just made. Outside that moment it is refused.
    """
    if post.author_id != user.pk or TextDocument.objects.filter(post=post, kind=TextDocument.Kind.CONCEPT).exists():
        raise PermissionDenied("Only the author starts the concept of new content.")
    content, plain = normalize_content(content=plain_text_to_content(text))
    document = TextDocument.objects.create(
        post=post, workspace=post.workspace, kind=TextDocument.Kind.CONCEPT, format=TextDocument.Format.RICH
    )
    version = TextVersion.objects.create(
        document=document,
        number=1,
        state=TextVersion.State.FINAL,
        source=TextVersion.Source.EDITOR,
        content=content,
        text=plain,
        created_by=user,
        finalized_at=timezone.now(),
    )
    if plain.strip():
        notify_text_version(version, user)
    return version


@transaction.atomic
def start_draft(document_id, user, *, source="editor"):
    """Start version 1 without saving an empty placeholder; also works after discard."""
    document = _document(document_id, user, write=True)
    if document.versions.filter(state=TextVersion.State.FINAL).exists():
        raise ConflictError("This text has a saved version. Reload the text.")
    draft = document.versions.filter(state=TextVersion.State.DRAFT).first()
    if draft is not None and not can_recover_orphan(draft, user):
        raise ConflictError("This text already has a draft.")
    if source not in TextVersion.Source.values:
        raise ValidationError("Choose a valid version source.")
    if draft is not None:
        draft.delete()
    content, text = normalize_content(markdown="", plain=document.format == TextDocument.Format.PLAIN)
    return TextVersion.objects.create(
        document=document,
        number=1,
        content=content,
        text=text,
        source=source,
        created_by=user,
        draft_owner=user,
        draft_heartbeat_at=timezone.now(),
    )


@transaction.atomic
def edit(version_id, user, *, source="editor"):
    """Create a draft copied from the current saved version; never resume implicitly."""
    base = get_version(version_id, user)
    document = _document(base.document_id, user, write=True)
    latest = document.versions.filter(state=TextVersion.State.FINAL).order_by("-number").first()
    if base.state != TextVersion.State.FINAL or latest.pk != base.pk:
        raise ConflictError("This version is no longer current. Reload the text.")
    draft = document.versions.filter(state=TextVersion.State.DRAFT).first()
    if draft is not None and not can_recover_orphan(draft, user):
        raise ConflictError("This text already has a draft.")
    if source not in TextVersion.Source.values:
        raise ValidationError("Choose a valid version source.")
    if draft is not None:
        draft.delete()
    return TextVersion.objects.create(
        document=document,
        number=_next_number(document),
        based_on=base,
        content=base.content,
        text=base.text,
        legacy_output_headings=base.legacy_output_headings,
        source=source,
        created_by=user,
        draft_owner=user,
        draft_heartbeat_at=timezone.now(),
    )


def _draft(version_id, user, expected_revision, *, recover_orphan=False):
    # Resolve only the parent ID; then serialize all draft operations on that parent.
    document_id = TextVersion.objects.filter(pk=version_id).values_list("document_id", flat=True).first()
    if document_id is None:
        raise ConflictError("This draft no longer exists. Reload the text.")
    document = _document(document_id, user, write=True)
    draft = document.versions.filter(pk=version_id).first()
    if draft is None or draft.state != TextVersion.State.DRAFT:
        raise ConflictError("This version is no longer a draft.")
    if draft.draft_owner_id != user.pk and not (recover_orphan and can_recover_orphan(draft, user)):
        raise PermissionDenied("This draft belongs to another editor.")
    if draft.revision != expected_revision:
        raise ConflictError("This draft changed in another tab. Reload the text.")
    return draft


def _assign_script_headings(document, content, heading_ids, previous=None):
    if document.kind != TextDocument.Kind.SCRIPT:
        raise ValidationError("Only a script can have output headings.")
    outputs = script_output_sections(document.post, include_trashed=True)
    stored = previous.content if previous is not None else None
    projected = project_script(previous, outputs) if previous is not None else None
    assign_output_headings(
        content,
        heading_ids,
        {row["id"]: row["label"] for row in outputs},
        previous=projected,
        stored=stored,
    )
    return (
        previous is not None
        and previous.legacy_output_headings
        and (output_heading_ids(projected) != output_heading_ids(stored))
    )


def _validate_output_sections(document, content, previous=None):
    """Only a script can link to its own outputs; a removed output may survive in a trusted base."""
    linked = set()
    error = "Choose top-level headings for outputs of this script."

    def visit(node, depth):
        output_id = (node.get("attrs") or {}).get("outputId")
        if output_id:
            if document.kind != TextDocument.Kind.SCRIPT or depth != 1 or node.get("type") != "heading":
                raise ValidationError(error)
            linked.add(output_id)
        for child in node.get("content", []):
            visit(child, depth + 1)

    visit(content, 0)
    if not linked:
        return
    previous_ids = set(output_heading_ids(previous or {}).values())
    allowed = {
        str(pk)
        for pk in PlatformPost.all_objects.filter(
            post_id=document.post_id,
            social_account__workspace_id=document.post.workspace_id,
            pk__in=linked,
        ).values_list("pk", flat=True)
    }
    if linked - allowed - previous_ids:
        raise ValidationError(error)


def project_script(version, outputs):
    """Refresh generated titles on read while keeping saved versions and their block order intact."""
    return project_output_headings(
        version.content,
        {row["id"]: row["label"] for row in outputs},
        legacy_generated=bool(version.device and version.source == TextVersion.Source.EDITOR),
        legacy_labels={row["id"]: row["legacyLabels"] for row in outputs} if version.legacy_output_headings else None,
    )


def _set_content(draft, content, markdown, output_headings=None):
    normalized, text = normalize_content(
        content=content, markdown=markdown, plain=draft.document.format == TextDocument.Format.PLAIN
    )
    reference = draft.based_on if draft.based_on and draft.content == draft.based_on.content else draft
    had_implicit_headings = False
    if output_headings is not None:
        had_implicit_headings = _assign_script_headings(draft.document, normalized, output_headings, reference)
    elif markdown is not None and draft.document.kind == TextDocument.Kind.SCRIPT:
        if text == draft.text:
            normalized = draft.content
        else:
            projected = project_script(reference, script_output_sections(draft.document.post))
            if output_heading_ids(projected):
                _, projected_text = normalize_content(content=projected)
                if text != projected_text:
                    raise ValidationError("Include output_headings when editing Markdown with output headings.")
                normalized, text = draft.content, draft.text
    _validate_output_sections(draft.document, normalized, draft.content)
    if normalized != draft.content or had_implicit_headings:
        draft.legacy_output_headings = False
    draft.content, draft.text = normalized, text
    draft.revision += 1
    draft.draft_heartbeat_at = timezone.now()


@transaction.atomic
def update_draft(version_id, user, *, expected_revision, content=None, markdown=None):
    draft = _draft(version_id, user, expected_revision)
    _set_content(draft, content, markdown)
    draft.save(update_fields=["content", "text", "legacy_output_headings", "revision", "draft_heartbeat_at"])
    return draft


@transaction.atomic
def save(version_id, user, *, expected_revision, content=None, markdown=None, output_headings=None):
    draft = _draft(version_id, user, expected_revision)
    _set_content(draft, content, markdown, output_headings)
    base = draft.based_on
    if (
        base is not None
        and draft.content == base.content
        and draft.legacy_output_headings == base.legacy_output_headings
    ):
        draft.delete()
        return base
    draft.state = TextVersion.State.FINAL
    draft.finalized_at = timezone.now()
    draft.draft_owner = None
    draft.draft_heartbeat_at = None
    draft.save()
    notify_text_version(draft, user)
    return draft


@transaction.atomic
def discard(version_id, user, *, expected_revision):
    draft = _draft(version_id, user, expected_revision, recover_orphan=True)
    draft.delete()


@transaction.atomic
def save_caption(post_id, platform_post_id, user, text, *, base_version_id=None, source="editor"):
    """Save a channel caption as a new version and copy it to the channel variant (F9-B01).

    The same rules as the Caption tab: the post is locked, the channel limit is checked,
    the base must be the newest saved version (``ConflictError`` otherwise) and the caption
    is only ever written by a new version. A channel without history starts it from the
    caption it currently has, so ``base_version_id`` must then be empty.
    Returns ``(version, changed)`` (a ``CaptionSave``); saving an identical text creates no version.

    Every caption write (JR detail, REST, MCP) goes through here, so here a copy carrying an approval
    whose caption changed goes back to review where the approval mode requires it, a planned one out
    of the plan (P-025, P1-B36, P1-B37); ``.returned`` names those copies.
    """
    post = get_object_or_404(Post.objects.select_for_update().select_related("workspace"), pk=post_id)
    _authorize(TextDocument(post=post), user, write=True)
    # The snapshot locks all copies in the publisher's order before this one is read (P1-B37).
    before = reviewed_content(post)
    variant = (
        PlatformPost.objects.select_for_update(of=("self",))
        .select_related("social_account__jrc_channel")
        .get(pk=platform_post_id, post=post)
    )
    if not channel_enabled(variant.social_account):
        raise ValidationError("Enable this channel before editing its caption.")
    saved, changed = _save_caption_version(post, variant, user, text, base_version_id, source)
    return CaptionSave(saved, changed, return_edited_to_review(post, before))


def _save_caption_version(post, variant, user, text, base_version_id, source):
    account = variant.social_account
    if account.caption_wire_length(text) > account.char_limit:
        raise ValidationError(f"Caption exceeds the {account.char_limit}-character limit.")
    document = TextDocument.objects.filter(platform_post=variant, kind=TextDocument.Kind.CAPTION).first()
    created = False
    if document is None:
        if base_version_id is not None:
            raise ConflictError("This caption has no saved version yet. Reload the text.")
        if not (variant.effective_caption or "").strip():
            document = create_document(
                post.pk,
                user,
                kind=TextDocument.Kind.CAPTION,
                platform_post_id=variant.pk,
                format=TextDocument.Format.PLAIN,
                content={"text": text},
                source=source,
            )
            saved = document.versions.get(state=TextVersion.State.FINAL)
            variant.platform_specific_caption = saved.text
            variant.save(update_fields=["platform_specific_caption", "updated_at"])
            if text.strip():
                notify_text_version(saved, user)
            return saved, True
        document = create_document(
            post.pk,
            user,
            kind=TextDocument.Kind.CAPTION,
            platform_post_id=variant.pk,
            format=TextDocument.Format.PLAIN,
            content={"text": variant.effective_caption},
            source=source,
        )
        base = document.versions.filter(state=TextVersion.State.FINAL).order_by("-number").first()
        created = True
    else:
        base = (
            document.versions.filter(pk=base_version_id, state=TextVersion.State.FINAL).first()
            if base_version_id is not None
            else None
        )
        if base is None:
            raise ConflictError("This caption changed in another place. Reload the text.")
    draft = edit(base.pk, user, source=source)
    saved = save(draft.pk, user, expected_revision=0, content={"text": text})
    variant.platform_specific_caption = saved.text
    variant.save(update_fields=["platform_specific_caption", "updated_at"])
    return saved, created or saved.pk != base.pk


@transaction.atomic
def copy_concept_to_script(post_id, user, *, source="editor"):
    """Save the newest saved concept as a new script version (P1-B08, "Use as script draft").

    Same rules as any other script write: only text editors, never over somebody's open
    script draft (``ConflictError``), saved versions stay as they are. Copying a text the
    script already has creates no version. Returns ``(version, changed)``.
    """
    post = get_object_or_404(Post.objects.select_for_update().select_related("workspace"), pk=post_id)
    _authorize(TextDocument(post=post), user, write=True)
    concept = (
        TextVersion.objects.filter(
            document__post=post, document__kind=TextDocument.Kind.CONCEPT, state=TextVersion.State.FINAL
        )
        .order_by("-number")
        .first()
    )
    if concept is None or not concept.text.strip():
        raise ValidationError("Save a concept version first.")
    script = TextDocument.objects.filter(post=post, kind=TextDocument.Kind.SCRIPT).first()
    if script is None:
        document = create_document(post.pk, user, content=concept.content, source=source)
        return document.versions.get(state=TextVersion.State.FINAL), True
    base = script.versions.filter(state=TextVersion.State.FINAL).order_by("-number").first()
    if script.versions.filter(state=TextVersion.State.DRAFT).exists():
        raise ConflictError("Someone is editing the script. Try again after their draft is saved or discarded.")
    draft = edit(base.pk, user, source=source) if base else start_draft(script.pk, user, source=source)
    saved = save(draft.pk, user, expected_revision=0, content=concept.content)
    return saved, base is None or saved.pk != base.pk


# P2-B08: automatic saving and its version rule (Honza's decision). The first edit of a field creates a
# new version; further edits by the same person on the same device within 15 minutes of the last edit
# write into that version, otherwise a new version starts; an edit without a change creates nothing.
AMEND_WINDOW = timedelta(minutes=15)
_DEVICE = re.compile(r"[A-Za-z0-9-]{8,64}")


class AutosaveResult(NamedTuple):
    """``version`` holds the text now (``None``: nothing saved yet); ``created`` a new version started;
    ``changed`` anything was written; ``concurrent`` the newest version somebody saved after the one
    the editor started from (the editor tells its person); ``returned`` the channel copies the change
    sent back to review (captions, ``apps.approvals.edits``)."""

    version: object
    created: bool
    changed: bool
    concurrent: object
    returned: list


def clean_device(value):
    if not isinstance(value, str) or not _DEVICE.fullmatch(value):
        raise ValidationError("Reload the page to keep saving.")
    return value


def is_open_for(version, user, device, now=None):
    """May ``user`` on ``device`` keep writing into ``version`` instead of starting a new one?

    Only the newest saved version, by its author, from the device that wrote it, within 15 minutes of
    its last edit. An approval decision on the content since the version started closes it, so the
    text a reviewer decided on stays a version of its own.
    """
    from apps.approvals.models import ApprovalAction

    now = now or timezone.now()
    if (
        version.state != TextVersion.State.FINAL
        or version.created_by_id != user.pk
        or not version.device
        or version.device != device
        or version.edited_at is None
        or now - version.edited_at > AMEND_WINDOW
    ):
        return False
    if (
        version.document.events.filter(created_at__gte=version.edited_at)
        .exclude(version_id=version.pk, action__in=["duplicate", "latest"])
        .exists()
    ):
        return False
    if version.comments.exists():
        return False
    return not ApprovalAction.objects.filter(
        post_id=version.document.post_id, created_at__gte=version.created_at
    ).exists()


def _autosave(document, user, *, content, text, base_version_id, revision, device, source):
    """Write ``content`` by the version rule. The caller holds the content lock and has authorized."""
    if source not in TextVersion.Source.values:
        raise ValidationError("Choose a valid version source.")
    finals = document.versions.filter(state=TextVersion.State.FINAL).select_related("document")
    latest = finals.order_by("-number").first()
    base = None
    if base_version_id:
        base = finals.filter(pk=base_version_id).first()
        if base is None:
            raise ConflictError("This text changed in another place. Reload the text.")
    # Somebody else's version saved after the one this editor started from is never written over.
    concurrent = latest if latest is not None and (base is None or latest.pk != base.pk) else None
    if base is not None:
        reference = base.content
        if base.legacy_output_headings and document.kind == TextDocument.Kind.SCRIPT:
            reference = project_script(base, script_output_sections(document.post))
    else:
        reference, _ = normalize_content(markdown="", plain=document.format == TextDocument.Format.PLAIN)
    _validate_output_sections(document, content, reference)
    if content == reference:
        return AutosaveResult(base, False, False, concurrent, [])
    if (
        latest is not None
        and not (document.kind == TextDocument.Kind.SCRIPT and latest.legacy_output_headings)
        and latest.content == content
        and latest.created_by_id == user.pk
        and latest.device == device
    ):
        # A request repeated after a lost answer (same text, author and device as the newest version):
        # that version already holds it, so nothing is written and nobody is told about a conflict.
        return AutosaveResult(latest, False, False, None, [])
    now = timezone.now()
    if (
        base is not None
        and concurrent is None
        # The first edit saves explicit headings in a new version and keeps the legacy base intact.
        and not (document.kind == TextDocument.Kind.SCRIPT and base.legacy_output_headings)
        and type(revision) is int
        and base.revision == revision
        and is_open_for(base, user, device, now)
    ):
        base.content, base.text = content, text
        base.revision += 1
        base.edited_at = base.finalized_at = now
        base.save(update_fields=["content", "text", "revision", "edited_at", "finalized_at"])
        return AutosaveResult(base, False, True, None, [])
    # Numbers never collide with a draft another writer (REST, MCP) holds inside its transaction.
    number = _next_number(document)
    version = TextVersion.objects.create(
        document=document,
        number=number,
        state=TextVersion.State.FINAL,
        content=content,
        text=text,
        based_on=base,
        source=source,
        created_by=user,
        finalized_at=now,
        edited_at=now,
        device=device,
    )
    notify_text_version(version, user)
    return AutosaveResult(version, True, True, concurrent, [])


@transaction.atomic
def autosave_text(post_id, user, *, kind, content, base_version_id, revision, device, source="editor"):
    """Automatic saving of the Script and Concept editors (P2-B08); see ``AMEND_WINDOW``.

    ``base_version_id`` is the saved version the editor shows and edits (``None`` before the first
    version), ``revision`` its revision as the editor last saw it: another tab that wrote into the
    version meanwhile makes this save a new version instead of overwriting that tab's text.
    """
    if kind not in (TextDocument.Kind.SCRIPT, TextDocument.Kind.CONCEPT):
        raise ValidationError("Choose a valid text.")
    post = get_object_or_404(Post.objects.select_for_update().select_related("workspace"), pk=post_id)
    _authorize(TextDocument(post=post), user, write=True)
    device = clean_device(device)
    content, text = normalize_content(content=content)
    document = TextDocument.objects.filter(post=post, kind=kind).first()
    if document is None:
        if base_version_id:
            raise ConflictError("This text changed in another place. Reload the text.")
        empty, _ = normalize_content(markdown="")
        if content == empty:
            return AutosaveResult(None, False, False, None, [])
        document = TextDocument(post=post, workspace=post.workspace, kind=kind, format=TextDocument.Format.RICH)
        document.full_clean()
        document.save()
    return _autosave(
        document,
        user,
        content=content,
        text=text,
        base_version_id=base_version_id,
        revision=revision,
        device=device,
        source=source,
    )


@transaction.atomic
def autosave_caption(post_id, platform_post_id, user, text, *, base_version_id, revision, device, source="editor"):
    """Automatic saving of a channel caption (P2-B08): the version rule of ``autosave_text`` and the
    rules of ``save_caption`` (limit, history starting from the copy's current caption, the copy's
    caption follows the newest version, approval mode).

    Every change, also one written into an open version, is checked against the approval mode:
    a copy carrying an approval goes back to review whenever what it would publish changed.
    """
    post = get_object_or_404(Post.objects.select_for_update().select_related("workspace"), pk=post_id)
    _authorize(TextDocument(post=post), user, write=True)
    device = clean_device(device)
    if not isinstance(text, str):
        raise ValidationError("Provide the caption text.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    before = reviewed_content(post)
    variant = (
        PlatformPost.objects.select_for_update(of=("self",))
        .select_related("social_account__jrc_channel")
        .get(pk=platform_post_id, post=post)
    )
    account = variant.social_account
    if not channel_enabled(account):
        raise ValidationError("Enable this channel before editing its caption.")
    if account.caption_wire_length(text) > account.char_limit:
        raise ValidationError(f"Caption exceeds the {account.char_limit}-character limit.")
    document = TextDocument.objects.filter(platform_post=variant, kind=TextDocument.Kind.CAPTION).first()
    if document is None:
        if base_version_id:
            raise ConflictError("This caption changed in another place. Reload the text.")
        current = variant.effective_caption or ""
        if text.strip() == current.strip():
            return AutosaveResult(None, False, False, None, [])
        document = TextDocument(
            post=post,
            workspace=post.workspace,
            kind=TextDocument.Kind.CAPTION,
            platform_post=variant,
            format=TextDocument.Format.PLAIN,
        )
        document.full_clean()
        document.save()
        if current.strip():
            # The history starts from the caption the copy already had, as with ``save_caption``.
            first = TextVersion.objects.create(
                document=document,
                number=1,
                state=TextVersion.State.FINAL,
                content={"text": current},
                text=current,
                source=source,
                created_by=user,
                finalized_at=timezone.now(),
            )
            base_version_id, revision = first.pk, first.revision
    content, plain = normalize_content(content={"text": text}, plain=True)
    result = _autosave(
        document,
        user,
        content=content,
        text=plain,
        base_version_id=base_version_id,
        revision=revision,
        device=device,
        source=source,
    )
    if not result.changed:
        return result
    variant.platform_specific_caption = result.version.text
    variant.save(update_fields=["platform_specific_caption", "updated_at"])
    return result._replace(returned=return_edited_to_review(post, before))


def latest_saved_captions(platform_post_ids):
    """Map PlatformPost id to its newest saved caption version (F6-B02).

    Read-only helper for screens that must show the single source of truth for a
    channel caption. Callers authorise access to the owning post themselves. Channels
    without a saved version are absent from the result.
    """
    versions = TextVersion.objects.filter(
        document__kind=TextDocument.Kind.CAPTION,
        document__platform_post_id__in=list(platform_post_ids),
        state=TextVersion.State.FINAL,
    ).select_related("document")
    # Ordered by number, so the last version written per channel is the newest one.
    return {version.document.platform_post_id: version for version in versions.order_by("number")}


@transaction.atomic
def name_version(version_id, user, name):
    """Name saved text without modifying its content, author or saved time."""
    from .models import TextVersionLabel, TextVersionNameChange

    version = TextVersion.objects.select_related("document").get(pk=version_id)
    document = _document(version.document_id, user, write=True)
    version = document.versions.get(pk=version_id, state=TextVersion.State.FINAL)
    if not isinstance(name, str) or len(name.strip()) > 100:
        raise ValidationError("Use a version name of at most 100 characters.")
    name = name.strip()
    old_name = version.name
    if name != old_name:
        TextVersionLabel.objects.update_or_create(version=version, defaults={"name": name})
        TextVersionNameChange.objects.create(version=version, old_name=old_name, new_name=name, user=user)
    return name


def _next_number(document):
    # Trash and permanent deletion must never make a number available again.
    saved = TextVersion.all_objects.filter(document=document).aggregate(value=Max("number"))["value"] or 0
    recorded = document.events.aggregate(value=Max("number"))["value"] or 0
    return max(saved, recorded) + 1


def _record(version, user, action):
    document = version.document
    TextVersionEvent.objects.create(
        post=document.post,
        document=document,
        version=version,
        number=version.number,
        kind=document.kind,
        output_label=document.platform_post.output_title[:255] if document.platform_post_id else "",
        action=action,
        user=user,
    )


def _action_version(version_id, user, *, action):
    # Same lock order as all autosaves: post, then document, then version.
    try:
        document_id, post_id = (
            TextVersion.all_objects.filter(pk=version_id).values_list("document_id", "document__post_id").get()
        )
    except TextVersion.DoesNotExist as exc:
        raise ConflictError("This version no longer exists. Reload the text.") from exc
    get_object_or_404(Post.objects.select_for_update(), pk=post_id)
    document = (
        TextDocument.objects.select_for_update(of=("self",))
        .select_related("post__workspace", "platform_post")
        .get(pk=document_id)
    )
    trashed = action in {"restore", "purge"}
    membership = _authorize(document, user, write=not trashed and action != "trash")
    if (trashed and not can_manage_trash(membership, document.post, permanently=action == "purge")) or (
        action == "trash" and not can_move_to_trash(document.post, membership)
    ):
        raise PermissionDenied("You cannot change Trash for this content.")
    try:
        version = (
            TextVersion.all_objects.select_for_update(of=("self",))
            .select_related("document__platform_post")
            .get(
                pk=version_id,
                state=TextVersion.State.FINAL,
                trashed_at__isnull=not trashed,
            )
        )
    except TextVersion.DoesNotExist as exc:
        raise ConflictError("This version changed in another place. Reload the text.") from exc
    if document.versions.filter(state=TextVersion.State.DRAFT).exists():
        raise ConflictError("Someone is editing this text. Save or discard their draft first.")
    return version


def _sync_caption(document):
    if document.kind != TextDocument.Kind.CAPTION:
        return []
    before = reviewed_content(document.post)
    latest = document.versions.filter(state=TextVersion.State.FINAL).order_by("-number").first()
    variant = PlatformPost.objects.select_for_update().get(pk=document.platform_post_id)
    if variant.platform_specific_caption == latest.text:
        return []
    if variant.social_account.caption_wire_length(latest.text) > variant.social_account.char_limit:
        raise ValidationError("This caption exceeds the output's current character limit.")
    variant.platform_specific_caption = latest.text
    variant.save(update_fields=["platform_specific_caption", "updated_at"])
    return return_edited_to_review(document.post, before)


@transaction.atomic
def version_action(version_id, user, action, *, device=None):
    """Explicit actions close older autosave windows; a UI copy opens its own window.

    Making an older text latest appends a copy with a new number: immutable saved versions,
    their comments and references keep their original identities.
    """
    if not isinstance(action, str) or action not in {"duplicate", "latest", "trash"}:
        raise ValidationError("Choose a valid version action.")
    device = clean_device(device) if device is not None else ""
    version = _action_version(version_id, user, action=action)
    document = version.document
    if (
        action == "latest"
        and document.versions.filter(state=TextVersion.State.FINAL).order_by("-number").first() == version
    ):
        raise ValidationError("This version is already the latest.")
    if action == "trash":
        if document.versions.filter(state=TextVersion.State.FINAL).count() <= 1:
            raise ValidationError("The only saved version cannot be moved to Trash.")
        version.trashed_at = timezone.now()
        version.save(update_fields=["trashed_at"])
        _record(version, user, "trash")
    else:
        copied = TextVersion.objects.create(
            document=document,
            number=_next_number(document),
            state=TextVersion.State.FINAL,
            content=version.content,
            text=version.text,
            legacy_output_headings=version.legacy_output_headings,
            based_on=version,
            created_by=user,
            finalized_at=timezone.now(),
            device=device,
            edited_at=timezone.now() if device else None,
        )
        if version.name:
            from .models import TextVersionLabel

            TextVersionLabel.objects.create(version=copied, name=version.name)
        _record(copied, user, action)
        notify_text_version(copied, user)
        version = copied
    returned = _sync_caption(document)
    return version, returned


@transaction.atomic
def manage_version_trash(version_id, user, *, permanently=False):
    action = "purge" if permanently else "restore"
    version = _action_version(version_id, user, action=action)
    _record(version, user, action)
    if permanently:
        # Clear references without modifying any saved content; the database trigger permits
        # precisely removing a link to a version already in Trash.
        version.comments.all().delete()
        version.delete()
    else:
        version.trashed_at = None
        version.save(update_fields=["trashed_at"])
        # Restoring retains the version's number; restoring the newest also restores its text.
        _sync_caption(version.document)
    return version.document.post


_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def workspace_text_colors(workspace_id):
    """The custom text colors of a workspace by slot (P2-B50); empty slots are not listed."""
    row = WorkspaceTextColors.objects.filter(workspace_id=workspace_id).only("colors").first()
    return list(row.colors) if row else []


def workspace_highlight_colors(workspace_id):
    """The independent custom highlight colors of a workspace by slot."""
    row = WorkspaceTextColors.objects.filter(workspace_id=workspace_id).only("highlight_colors").first()
    return list(row.highlight_colors) if row else []


def add_workspace_text_color(workspace_id, color):
    """Store a custom color in the first free slot, or over the oldest one when all slots are used."""
    if not isinstance(color, str) or not _HEX_COLOR.fullmatch(color):
        raise ValidationError("Enter a color as six hex digits, for example #1a2b3c.")
    color = color.lower()
    with transaction.atomic():
        WorkspaceTextColors.objects.get_or_create(workspace_id=workspace_id)
        row = WorkspaceTextColors.objects.select_for_update().get(workspace_id=workspace_id)
        colors = list(row.colors)
        if color in colors:
            return colors
        if len(colors) < WorkspaceTextColors.SLOTS:
            colors.append(color)
        else:
            colors[row.cursor % WorkspaceTextColors.SLOTS] = color
            row.cursor = (row.cursor + 1) % WorkspaceTextColors.SLOTS
        row.colors = colors
        row.save(update_fields=["colors", "cursor", "updated_at"])
    return colors


def add_workspace_highlight_color(workspace_id, color):
    """Store a highlight color in its own eight slots, replacing the oldest when full."""
    if not isinstance(color, str) or not _HEX_COLOR.fullmatch(color):
        raise ValidationError("Enter a color as six hex digits, for example #1a2b3c.")
    color = color.lower()
    with transaction.atomic():
        WorkspaceTextColors.objects.get_or_create(workspace_id=workspace_id)
        row = WorkspaceTextColors.objects.select_for_update().get(workspace_id=workspace_id)
        colors = list(row.highlight_colors)
        if color in colors:
            return colors
        if len(colors) < WorkspaceTextColors.SLOTS:
            colors.append(color)
        else:
            colors[row.highlight_cursor % WorkspaceTextColors.SLOTS] = color
            row.highlight_cursor = (row.highlight_cursor + 1) % WorkspaceTextColors.SLOTS
        row.highlight_colors = colors
        row.save(update_fields=["highlight_colors", "highlight_cursor", "updated_at"])
    return colors
