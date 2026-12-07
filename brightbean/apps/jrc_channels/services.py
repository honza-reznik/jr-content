import hashlib
import json
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.social_accounts.models import SocialAccount

from .models import ChannelProfile

MANUAL_PLATFORMS = frozenset(
    {"instagram", "facebook", "linkedin_personal", "linkedin_company", "tiktok", "youtube", "custom"}
)


class FormatChangeConfirmationError(Exception):
    def __init__(self, output_count):
        self.output_count = output_count


class FormatConflictError(Exception):
    pass


def formats_revision(profile):
    stored = json.dumps(profile.output_formats, sort_keys=True).encode()
    return hashlib.sha256(stored).hexdigest()


def _confirm_image_restriction(account, output_format, confirmed_outputs):
    from apps.composer.models import PlatformPost

    affected = (
        PlatformPost.all_objects.filter(
            social_account=account,
            output_format=output_format,
            content_items__kind="image",
            content_items__trashed_at__isnull=True,
        )
        .distinct()
        .count()
    )
    if affected and str(affected) != confirmed_outputs:
        raise FormatChangeConfirmationError(affected)


@transaction.atomic
def change_channel_format(
    account, action, value, *, allows_images=None, confirmed_outputs=None, name="", expected_revision=None
):
    """Serialize changes on the profile also locked by output creation; never leave it empty."""
    from apps.composer.models import PlatformPost
    from apps.composer.output_formats import (
        CUSTOM_FORMAT_PREFIX,
        channel_formats,
        channel_settings,
        default_allows_images,
        formats_for,
    )

    profile = ChannelProfile.objects.select_for_update().get(social_account=account)
    if expected_revision is not None and expected_revision != formats_revision(profile):
        raise FormatConflictError("Formats changed in another window. Reload the page before editing again.")
    rows = list(channel_settings(profile.social_account))
    removed = [row for row in channel_settings(profile.social_account, include_removed=True) if row.get("removed")]
    index = next((i for i, row in enumerate(rows) if row["format"] == value), None)
    if action in {"add_custom", "rename_custom"}:
        if action == "rename_custom" and (index is None or "name" not in rows[index]):
            raise ValidationError("Choose an enabled custom format.")
        name = (name or "").strip()
        if not name or len(name) > 100:
            raise ValidationError("Enter a format name of 1–100 characters.")
        names = {**formats_for(account.platform), **channel_formats(profile.social_account)}
        if any(
            label.casefold() == name.casefold()
            for key, label in names.items()
            if action != "rename_custom" or key != value
        ):
            raise ValidationError("This channel already has a format with that name.")
        if action == "add_custom":
            rows.append(
                {"format": CUSTOM_FORMAT_PREFIX + uuid4().hex, "name": name, "allows_images": bool(allows_images)}
            )
        else:
            rows[index]["name"] = name
    elif action == "add" and index is None:
        if value not in formats_for(account.platform):
            raise ValidationError("Choose a format supported by this platform.")
        rows.append(
            {"format": value, "allows_images": default_allows_images(value) if allows_images is None else allows_images}
        )
    elif index is None:
        raise ValidationError("This format is no longer enabled.")
    elif action == "remove":
        if len(rows) == 1:
            raise ValidationError("A channel must have at least one format.")
        row = rows[index]
        if "name" in row:
            count = PlatformPost.all_objects.filter(social_account=account, output_format=value).count()
            if count and str(count) != confirmed_outputs:
                raise FormatChangeConfirmationError(count)
            if count:
                removed.append({**row, "removed": True})
        else:
            _confirm_image_restriction(account, value, confirmed_outputs)
        rows.pop(index)
    elif action == "default":
        rows.insert(0, rows.pop(index))
    elif action in {"up", "down"}:
        target = index + (-1 if action == "up" else 1)
        if 0 <= target < len(rows):
            rows[index], rows[target] = rows[target], rows[index]
    elif action == "images":
        if rows[index]["allows_images"] and not allows_images:
            _confirm_image_restriction(account, value, confirmed_outputs)
        rows[index] = {**rows[index], "allows_images": bool(allows_images)}
    elif action != "add":
        raise ValidationError("Choose a valid format action.")
    profile.output_formats = rows + removed
    profile.save(update_fields=["output_formats", "updated_at"])
    account._state.fields_cache.pop("jrc_channel", None)
    return profile


@transaction.atomic
def create_manual_channel(workspace, platform, name, handle="", *, display_name="", profile_url=""):
    """Create a local channel without OAuth, credentials or analytics backfill."""
    if platform not in MANUAL_PLATFORMS:
        raise ValidationError({"platform": "This platform is not supported for manual channels"})
    account = SocialAccount(
        workspace=workspace,
        platform=platform,
        account_platform_id=f"manual:{uuid4()}",
        account_name=name,
        account_handle=handle,
        connection_status=SocialAccount.ConnectionStatus.CONNECTED,
    )
    account._skip_analytics_backfill = True
    account.full_clean()
    account.save()
    from apps.composer.output_formats import initial_channel_formats

    profile = ChannelProfile(
        social_account=account,
        kind=ChannelProfile.Kind.CUSTOM if platform == "custom" else ChannelProfile.Kind.MANUAL,
        display_name=display_name,
        profile_url=profile_url,
        output_formats=initial_channel_formats(platform),
    )
    profile.full_clean()
    profile.save()
    return account


@transaction.atomic
def set_channel_enabled(account, *, enabled):
    """Keep local visibility and the upstream connected filter in agreement."""
    locked = SocialAccount.objects.select_for_update().get(pk=account.pk)
    profile = ChannelProfile.objects.select_for_update().get(social_account=locked)
    profile.is_enabled = enabled
    profile.save(update_fields=["is_enabled", "updated_at"])
    locked.connection_status = (
        SocialAccount.ConnectionStatus.CONNECTED if enabled else SocialAccount.ConnectionStatus.DISCONNECTED
    )
    locked.last_error = ""
    locked._jrc_allow_status_change = True
    try:
        locked.save(update_fields=["connection_status", "last_error", "updated_at"])
    finally:
        locked._jrc_allow_status_change = False
    account.connection_status = locked.connection_status
    account.last_error = locked.last_error
    # Invalidate a possibly cached reverse relation on the caller.
    account._state.fields_cache.pop("jrc_channel", None)
    return account
