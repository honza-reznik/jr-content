from django import template

from apps.calendar.drag import (
    calendar_date_revision,
    can_bulk_draft,
    can_bulk_publish,
    drop_refusal,
    output_trash_refusal,
)

register = template.Library()


@register.filter
def can_drop(pp, membership):
    """Is this calendar chip offered as draggable? The same rule as the drop endpoint (P1-B34)."""
    return bool(pp.social_account_id) and drop_refusal(pp, membership, date_only=True) is None


@register.filter
def can_trash_output(pp, membership):
    return bool(pp.social_account_id) and not output_trash_refusal(pp, membership)


@register.filter
def can_draft_output(pp, membership):
    return bool(pp.social_account_id) and can_bulk_draft(pp, membership)


@register.filter
def can_publish_output(pp, membership):
    return bool(pp.social_account_id) and can_bulk_publish(pp, membership)


@register.filter
def publication_date(output):
    from apps.jrc_production.output_dates import output_date

    return output_date(output)


@register.filter
def calendar_revision(at):
    return calendar_date_revision(at)
