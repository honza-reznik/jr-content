# JR Content: přidáno 2026-11-14 (blok P2-B14), AGPL-3.0.
"""Built-in and channel-specific output formats.

An *output* is a channel copy (``PlatformPost``) plus its format, e.g. YouTube · Video next to
YouTube · Shorts, or Instagram · Reel next to Instagram · Story. Each output keeps its own video,
caption, thumbnail and publication date because each is its own ``PlatformPost``.

Built-ins use the platform's own word for the format. Custom formats use a stable channel-specific
ID and retain their name and media settings after removal so existing outputs can still use them.
"""

from django.db import models

CUSTOM_FORMAT_PREFIX = "custom_"


def is_custom_format(value):
    return isinstance(value, str) and value.startswith(CUSTOM_FORMAT_PREFIX)


class OutputFormat(models.TextChoices):
    LONG_FORM = "long_form", "Long form"
    SHORT_FORM = "short_form", "Short form"
    STORY = "story", "Story"
    POST = "post", "Post"


# Display order of the formats (the shotlist sub-tabs and the output switchers follow it).
FORMAT_ORDER = [OutputFormat.LONG_FORM, OutputFormat.SHORT_FORM, OutputFormat.STORY, OutputFormat.POST]

# Formats each platform offers, in display order, with the platform's own name for the format.
# The first one is the default of a new output on that platform. Platforms not listed offer every
# format under its generic name (custom channels such as Forendors), defaulting to a post.
PLATFORM_FORMATS = {
    "youtube": {OutputFormat.LONG_FORM: "Video", OutputFormat.SHORT_FORM: "Shorts"},
    "instagram": {OutputFormat.SHORT_FORM: "Reel", OutputFormat.STORY: "Story", OutputFormat.POST: "Post"},
    "instagram_login": {OutputFormat.SHORT_FORM: "Reel", OutputFormat.STORY: "Story", OutputFormat.POST: "Post"},
    "facebook": {
        OutputFormat.POST: "Post",
        OutputFormat.LONG_FORM: "Video",
        OutputFormat.SHORT_FORM: "Reel",
        OutputFormat.STORY: "Story",
    },
    "tiktok": {OutputFormat.SHORT_FORM: "Video"},
    "linkedin_personal": {OutputFormat.POST: "Post", OutputFormat.LONG_FORM: "Video"},
    "linkedin_company": {OutputFormat.POST: "Post", OutputFormat.LONG_FORM: "Video"},
}

_GENERIC = {
    OutputFormat.POST: "Post",
    OutputFormat.LONG_FORM: "Long form",
    OutputFormat.SHORT_FORM: "Short form",
    OutputFormat.STORY: "Story",
}

# The upstream ``PostType`` a format asks the publish engine for, per platform. Only where the
# platform has a distinct publishing path; everything else is left to the attached media.
_POST_TYPE_HINTS = {
    ("youtube", OutputFormat.LONG_FORM): "video",
    ("youtube", OutputFormat.SHORT_FORM): "short",
    ("instagram", OutputFormat.SHORT_FORM): "reel",
    ("instagram", OutputFormat.STORY): "story",
    ("instagram_login", OutputFormat.SHORT_FORM): "reel",
    ("instagram_login", OutputFormat.STORY): "story",
    ("facebook", OutputFormat.SHORT_FORM): "reel",
    ("facebook", OutputFormat.STORY): "story",
    ("facebook", OutputFormat.LONG_FORM): "video",
}

# Upstream ``platform_extra["post_type"]`` values of existing copies, mapped to a format when the
# copies become outputs (migration 0025). Anything else takes the platform default.
_POST_TYPE_TO_FORMAT = {
    "short": OutputFormat.SHORT_FORM,
    "reel": OutputFormat.SHORT_FORM,
    "story": OutputFormat.STORY,
    "video": OutputFormat.LONG_FORM,
    "image": OutputFormat.POST,
    "carousel": OutputFormat.POST,
    "text": OutputFormat.POST,
    "link": OutputFormat.POST,
}


def formats_for(platform):
    """``{format: platform name}`` of the formats a platform offers, default first."""
    return dict(PLATFORM_FORMATS.get(platform, _GENERIC))


def default_allows_images(output_format):
    return output_format in {OutputFormat.POST, OutputFormat.STORY}


def initial_channel_formats(platform):
    return [{"format": value, "allows_images": default_allows_images(value)} for value in formats_for(platform)]


def channel_settings(account, *, include_removed=False):
    """Ordered enabled formats; the first is the default. Non-JRC accounts keep upstream defaults."""
    from django.core.exceptions import ObjectDoesNotExist

    try:
        rows = account.jrc_channel.output_formats
    except ObjectDoesNotExist:
        rows = []
    names = formats_for(account.platform)
    # Bulk writes and old data may bypass profile validation. Offer supported formats only,
    # falling back to the platform defaults if none of the saved settings are usable.
    enabled = [
        {**row, "allows_images": row.get("allows_images", default_allows_images(row["format"]))}
        for row in rows
        if (row["format"] in names or (is_custom_format(row["format"]) and row.get("name")))
        and (include_removed or not row.get("removed"))
    ]
    return enabled or initial_channel_formats(account.platform)


def channel_formats(account):
    names = formats_for(account.platform)
    return {row["format"]: row.get("name") or names[row["format"]] for row in channel_settings(account)}


def channel_format_name(account, output_format):
    if is_custom_format(output_format):
        return next(
            (row["name"] for row in channel_settings(account, include_removed=True) if row["format"] == output_format),
            "Custom format",
        )
    return format_name(account.platform, output_format)


def channel_default(account):
    return next(iter(channel_formats(account)))


def channel_allows_images(account, output_format):
    return any(
        row["format"] == output_format and row["allows_images"]
        for row in channel_settings(account, include_removed=is_custom_format(output_format))
    )


def default_format(platform):
    return next(iter(formats_for(platform)))


def is_allowed(platform, output_format):
    return output_format in formats_for(platform)


def format_name(platform, output_format):
    """The platform's word for the format ("Shorts", "Reel"), or the generic one."""
    return formats_for(platform).get(output_format) or OutputFormat(output_format).label


def format_sort_key(output_format):
    try:
        return FORMAT_ORDER.index(output_format)
    except ValueError:
        return len(FORMAT_ORDER)


def post_type_hint(platform, output_format):
    """The ``PostType`` value the publish engine should use for this output, or ``None``."""
    return _POST_TYPE_HINTS.get((platform, output_format))


def format_from_post_type(platform, post_type):
    """The format an existing copy had in all but name (its upstream post type), else the default."""
    candidate = _POST_TYPE_TO_FORMAT.get(str(post_type or "").lower())
    if candidate and is_allowed(platform, candidate):
        return candidate
    return default_format(platform)


class OutputFormatField(models.CharField):
    """The output's format; an empty value takes the configured channel default when saved.

    ``pre_save`` runs for ``save()`` and ``bulk_create()`` alike, so every upstream path that creates a
    copy without knowing about formats (duplicate, recurrence, idea conversion, the API) still stores
    the channel default instead of an empty value that would sit outside the uniqueness rule.
    """

    def pre_save(self, model_instance, add):
        value = getattr(model_instance, self.attname)
        if not value:
            value = channel_default(model_instance.social_account)
            setattr(model_instance, self.attname, value)
        return value


def output_reversal_blockers(platform_post_model):
    """Why going back before outputs (migration ``composer.0025``) would lose data; empty when it would not.

    ``platform_post_model`` is the historical ``PlatformPost`` of a migration. Going back restores the
    old one-copy-per-channel rule and drops the format, which the forward migration later re-derives from
    the upstream post type. That loses data when one channel carries several outputs of one content
    (they cannot become one copy) or when an output's format is not the one re-derived (an Instagram
    Story added as an output would come back as a Reel). Checked before anything is dropped (P2-B14).
    """
    from django.db.models import Count

    several = (
        platform_post_model._base_manager.values("post_id", "social_account_id")
        .annotate(outputs=Count("id"))
        .filter(outputs__gt=1)
        .count()
    )
    rows = platform_post_model._base_manager.values_list(
        "output_format", "platform_extra", "social_account__platform"
    ).iterator(chunk_size=500)
    changed = sum(
        1
        for output_format, extra, platform in rows
        if output_format
        and output_format
        != format_from_post_type(platform, (extra if isinstance(extra, dict) else {}).get("post_type"))
    )
    blockers = []
    if several:
        blockers.append(f"{several} channel(s) carry more than one output of the same content")
    if changed:
        blockers.append(f"{changed} output(s) have a format the old schema cannot keep")
    return blockers
