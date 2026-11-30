# JR Content: přidáno 2026-11-04 (blok P1-B09), AGPL-3.0.
"""Shotlist of a content: what must be shot or created (P1-B09).

One set of rules for the Shotlist tab and the REST API. Every write locks the content row,
re-checks the member's rights and records added / checked / unchecked / removed items in
``ShotlistChange`` for the History tab. Every content has one automatic "Thumbnail photo"
item: it is a reminder for the shoot, checked off by hand, and cannot be deleted.

Each output has its own list. Lists written before an output exists and unmatched legacy lists
remain available on the content.
"""

from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Max, Q

from apps.composer.models import PlatformPost, Post

from .models import ShotlistChange, ShotlistItem, ShotlistVersion
from .services import content_membership

THUMBNAIL_TEXT = "Thumbnail photo"
MAX_TEXT = 300
MAX_NOTE = 1000
MAX_ITEMS = 200
GENERAL_KEY = "general"
ARCHIVE_PREFIX = "legacy:"


class ItemNotFoundError(Exception):
    """The item is not part of this content (or was deleted meanwhile)."""


def active_items_filter(prefix=""):
    # IS NULL also includes general items, which have no output.
    return Q(**{f"{prefix}platform_post__trashed_at__isnull": True}) & ~Q(
        **{f"{prefix}output_format__startswith": ARCHIVE_PREFIX}
    )


def with_shotlist_progress(posts):
    active = active_items_filter("jrc_shotlist_items__")
    return posts.annotate(
        shotlist_total=Count("jrc_shotlist_items", filter=active, distinct=True),
        shotlist_done=Count("jrc_shotlist_items", filter=active & Q(jrc_shotlist_items__is_done=True), distinct=True),
    )


def can_edit_shotlist(post, membership):
    """Team writes: owner, manager, editor, contributor on own content. Client and viewer read only."""
    permissions = membership.effective_permissions
    return permissions.get("create_posts", False) and (
        post.author_id == membership.user_id or permissions.get("edit_others_posts", False)
    )


def ensure_thumbnail_item(post):
    """Create the automatic item if it is missing; idempotent (one per content by constraint)."""
    item, _ = ShotlistItem.objects.get_or_create(
        post_id=post.pk,
        kind=ShotlistItem.Kind.THUMBNAIL,
        defaults={"text": THUMBNAIL_TEXT, "position": 0},
    )
    return item


def shotlist_choices(post, *, include_trashed=True):
    from apps.composer.output_formats import OutputFormat, format_sort_key

    outputs = PlatformPost.all_objects.filter(post=post).select_related("social_account__jrc_channel")
    if not include_trashed:
        outputs = outputs.filter(trashed_at__isnull=True)
    outputs = sorted(
        outputs,
        key=lambda output: (bool(output.trashed_at), format_sort_key(output.output_format), output.output_sort_key),
    )
    choices = {str(output.pk): output.output_title + (" (in Trash)" if output.trashed_at else "") for output in outputs}
    orphaned = set()
    for model in (ShotlistItem, ShotlistVersion):
        orphaned.update(
            model.objects.filter(post=post, platform_post__isnull=True)
            .exclude(output_format="")
            .values_list("output_format", flat=True)
        )

    def orphan_label(value):
        if value.startswith(ARCHIVE_PREFIX):
            key = value[len(ARCHIVE_PREFIX):]
            label = OutputFormat(key).label if key in OutputFormat.values else key or "General"
            return f"Legacy shared shotlist · {label} (archived)"
        return OutputFormat(value).label if value in OutputFormat.values else value

    choices.update((value, orphan_label(value)) for value in sorted(orphaned))
    if not outputs or all(output.trashed_at for output in outputs):
        return {GENERAL_KEY: "General", **choices}
    return {**choices, GENERAL_KEY: "General"}


def shotlist_formats(post):
    """Legacy format list for clients that still use a format instead of an output ID."""
    from apps.composer.output_formats import format_sort_key

    formats = set(post.platform_posts.values_list("output_format", flat=True))
    formats.update(
        key for key in shotlist_choices(post)
        if key != GENERAL_KEY and not key.startswith(ARCHIVE_PREFIX) and not _is_output_key(key)
    )
    return sorted(formats, key=format_sort_key)


def _is_output_key(value):
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def list_key(item):
    return str(item.platform_post_id or item.output_format or GENERAL_KEY)


def is_archived(post, key):
    return key.startswith(ARCHIVE_PREFIX) or (
        _is_output_key(key) and PlatformPost.all_objects.filter(post=post, pk=key, trashed_at__isnull=False).exists()
    )


def _list_fields(post, key, *, active=False):
    if active and key.startswith(ARCHIVE_PREFIX):
        raise ValidationError("The legacy shotlist is read only.")
    if _is_output_key(key):
        manager = PlatformPost.objects if active else PlatformPost.all_objects
        output = manager.filter(post=post, pk=key).first()
        if output is None:
            raise ValidationError("Choose an active output of this content.")
        return {"platform_post_id": output.pk, "output_format": output.output_format}
    return {"platform_post_id": None, "output_format": "" if key == GENERAL_KEY else key}


def items_for(post, output_format=None, *, formats=None):
    """All current items for progress, or one list addressed by output ID."""
    queryset = ShotlistItem.objects.filter(post_id=post.pk).select_related("updated_by")
    if output_format is None:
        return list(queryset.filter(active_items_filter()))
    choices = shotlist_choices(post) if formats is None else formats
    key = clean_format(post, output_format, choices)
    return [item for item in queryset if list_key(item) == key]


def clean_format(post, output_format, formats=None):
    """Resolve an output UUID or an unambiguous legacy format to a list key."""
    choices = shotlist_choices(post) if formats is None else formats
    if not output_format:
        return next(iter(choices), "")
    output_format = str(output_format)
    if output_format in choices:
        return output_format
    matches = list(post.platform_posts.filter(output_format=output_format).values_list("pk", flat=True)[:2])
    if len(matches) == 1:
        return str(matches[0])
    if matches:
        raise ValidationError("Choose a specific output for this format.")
    raise ValidationError("Choose an output of this content.")


def progress(items):
    return sum(1 for item in items if item.is_done), len(items)


def _clean_text(text):
    text = " ".join((text or "").split())
    if not text:
        raise ValidationError("Write what needs to be shot or created.")
    if len(text) > MAX_TEXT:
        raise ValidationError(f"Keep the item under {MAX_TEXT} characters.")
    return text


def _clean_note(note):
    note = (note or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(note) > MAX_NOTE:
        raise ValidationError(f"Keep the note under {MAX_NOTE} characters.")
    return note


def _lock(post, user, membership=None):
    """Lock the content, then authorize against the member's current role.

    ``membership`` is the API's key-narrowed one, read before the lock: it must allow the
    change too, but a role lowered while the request waited still wins.
    """
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    real = content_membership(post.workspace, user)
    if not can_edit_shotlist(post, real) or (membership is not None and not can_edit_shotlist(post, membership)):
        raise PermissionDenied("You cannot change the shotlist of this content.")
    return post


def _item(post, item_id):
    try:
        return (
            ShotlistItem.objects.select_for_update(of=("self",))
            .filter(active_items_filter())
            .get(pk=item_id, post_id=post.pk)
        )
    except (ShotlistItem.DoesNotExist, ValueError, TypeError, ValidationError):
        raise ItemNotFoundError("This shotlist item no longer exists. Reload the page.") from None


def _log(post, item, action, user):
    ShotlistChange.objects.create(post=post, item_id=item.pk, item_text=item.text, action=action, user=user)


@transaction.atomic
def add_item(post, user, text, note="", *, membership=None, output_format=""):
    """Add to the end of one format's list; empty ``output_format`` means the first list (P2-B14)."""
    post = _lock(post, user, membership)
    text, note = _clean_text(text), _clean_note(note)
    output_format = clean_format(post, output_format)
    ensure_thumbnail_item(post)
    existing = ShotlistItem.objects.filter(post_id=post.pk)
    if existing.filter(active_items_filter()).count() >= MAX_ITEMS:
        raise ValidationError(f"A shotlist can have at most {MAX_ITEMS} items.")
    last = existing.aggregate(last=Max("position"))["last"]
    item = ShotlistItem.objects.create(
        post=post,
        text=text,
        note=note,
        **_list_fields(post, output_format, active=True),
        position=0 if last is None else last + 1,
        created_by=user,
        updated_by=user,
    )
    _log(post, item, ShotlistChange.Action.ADDED, user)
    snapshot(post, output_format)
    return item


@transaction.atomic
def add_initial_items(post, user, lines):
    """The shotlist typed in the New content window (P2-B23): one item per line, one saved version.

    Same checks as ``add_item`` (editing right, item text, the item limit); the whole list is one
    change, so it is one version of the list rather than one per line.
    """
    post = _lock(post, user)
    texts = [_clean_text(line) for line in lines]
    output_format = clean_format(post, "")
    ensure_thumbnail_item(post)
    existing = ShotlistItem.objects.filter(post_id=post.pk)
    if existing.filter(active_items_filter()).count() + len(texts) > MAX_ITEMS:
        raise ValidationError(f"A shotlist can have at most {MAX_ITEMS} items.")
    last = existing.aggregate(last=Max("position"))["last"]
    position = 0 if last is None else last + 1
    for offset, text in enumerate(texts):
        item = ShotlistItem.objects.create(
            post=post,
            text=text,
            **_list_fields(post, output_format),
            position=position + offset,
            created_by=user,
            updated_by=user,
        )
        _log(post, item, ShotlistChange.Action.ADDED, user)
    return snapshot(post, output_format)


@transaction.atomic
def update_item(post, item_id, user, *, text=None, note=None, is_done=None, membership=None):
    post = _lock(post, user, membership)
    item = _item(post, item_id)
    fields = []
    if text is not None:
        text = _clean_text(text)
        if item.kind == ShotlistItem.Kind.THUMBNAIL and text != item.text:
            raise ValidationError("The thumbnail photo item cannot be renamed. Add a note instead.")
        if text != item.text:
            item.text = text
            fields.append("text")
    if note is not None:
        note = _clean_note(note)
        if note != item.note:
            item.note = note
            fields.append("note")
    action = None
    if is_done is not None and bool(is_done) != item.is_done:
        item.is_done = bool(is_done)
        fields.append("is_done")
        action = ShotlistChange.Action.DONE if item.is_done else ShotlistChange.Action.UNDONE
    if fields:
        item.updated_by = user
        item.save(update_fields=[*fields, "updated_by", "updated_at"])
    if action:
        _log(post, item, action, user)
    if fields:
        snapshot(post, list_key(item))
    return item


@transaction.atomic
def move_item(post, item_id, user, *, index=None, offset=None, membership=None):
    """Move an item to ``index`` (0-based) or by ``offset`` (-1 up, +1 down), clamped.

    The list is renumbered 0..n-1 without gaps, all under the content lock.
    """
    post = _lock(post, user, membership)
    item = _item(post, item_id)
    key = clean_format(post, list_key(item))
    ordered = [
        other
        for other in ShotlistItem.objects.select_for_update().filter(post_id=post.pk)
        if list_key(other) == key
    ]
    current = next(i for i, other in enumerate(ordered) if other.pk == item.pk)
    try:
        target = current + int(offset) if offset is not None else int(index)
    except (TypeError, ValueError):
        raise ValidationError("Choose a valid position.") from None
    others = [other for other in ordered if other.pk != item.pk]
    others.insert(max(0, min(target, len(others))), item)
    changed = []
    for position, other in enumerate(others):
        if other.position != position:
            other.position = position
            changed.append(other)
    if changed:
        ShotlistItem.objects.bulk_update(changed, ["position"])
    if item in changed:
        # Only the moved item records who moved it; its neighbours just renumber.
        item.updated_by = user
        item.save(update_fields=["updated_by", "updated_at"])
    item.refresh_from_db()
    if changed:
        snapshot(post, list_key(item))
    return item


@transaction.atomic
def delete_item(post, item_id, user, *, membership=None):
    post = _lock(post, user, membership)
    item = _item(post, item_id)
    if item.kind == ShotlistItem.Kind.THUMBNAIL:
        raise ValidationError("The thumbnail photo item cannot be deleted. Check it off when the photo is taken.")
    _log(post, item, ShotlistChange.Action.DELETED, user)
    output_format = list_key(item)
    item.delete()
    snapshot(post, output_format)


def snapshot_content(post, output_format=""):
    return [
        {"id": str(item.pk), "text": item.text, "note": item.note, "done": item.is_done}
        for item in items_for(post, output_format)
    ]


def state_token(post, output_format, content=None):
    """Fingerprint the displayed list; first comments must not silently pin a newer list."""
    import hashlib
    import json

    output_format = clean_format(post, output_format)
    content = snapshot_content(post, output_format) if content is None else content
    return hashlib.sha256(json.dumps([str(post.pk), output_format, content], sort_keys=True).encode()).hexdigest()


def current_version(post, output_format="", *, content=None):
    """Read only: a fresh/legacy list need not have a saved snapshot yet."""
    output_format = clean_format(post, output_format)
    latest = ShotlistVersion.objects.filter(post=post, **_list_fields(post, output_format)).last()
    content = snapshot_content(post, output_format) if content is None else content
    return latest if latest and latest.content == content else None


def adopt_unformatted_shotlist(post, output):
    """Keep item, version and comment identities when the first active output adopts the general list."""
    fields = {"platform_post": output, "output_format": output.output_format}
    unformatted = {"post": post, "platform_post__isnull": True, "output_format": ""}
    # General snapshots include the global thumbnail reminder and stay with the post.
    # Only current, ordinary items are adopted by the first output.
    ShotlistItem.objects.filter(**unformatted, kind=ShotlistItem.Kind.ITEM).update(**fields)


@transaction.atomic
def snapshot(post, output_format=""):
    """Record the current list only when changed. Serializes with all shotlist writers."""
    post = Post.objects.select_for_update().get(pk=post.pk)
    ensure_thumbnail_item(post)
    output_format = clean_format(post, output_format)
    content = snapshot_content(post, output_format)
    fields = _list_fields(post, output_format)
    latest = ShotlistVersion.objects.filter(post=post, **fields).last()
    if output_format.startswith(ARCHIVE_PREFIX):
        if latest is None:
            raise ValidationError("The legacy shotlist is read only.")
        return latest
    if latest and latest.content == content:
        return latest
    return ShotlistVersion.objects.create(
        post=post, **fields, number=latest.number + 1 if latest else 1, content=content
    )
