# JR Content: přidáno 2026-11-29 (blok P2-B48, JRC-91, JRC-85), AGPL-3.0.
"""Publication dates of a content's outputs: detail header tags, board cards and calendar chip labels.

Each output (``PlatformPost``) has its own date and state; the content's own Target date
(``Post.proposed_publish_at``) is optional and only stands in when no output has a date.
"""

from dataclasses import dataclass
from datetime import datetime

from apps.composer.models import PlatformPost

# The state of one output's date (AK1, AK6): a proposal, planned (scheduled), published by hand or
# by the publisher, or no date at all.
PROPOSED, PLANNED, PUBLISHED, PUBLISHED_MANUALLY, UNDATED = (
    "proposed",
    "planned",
    "published",
    "published_manually",
    "undated",
)
STATE_LABELS = {
    PROPOSED: "Proposed",
    PLANNED: "Planned",
    PUBLISHED: "Published",
    PUBLISHED_MANUALLY: "Published (manually)",
    UNDATED: "No date",
}
_PLANNED_STATUSES = (PlatformPost.Status.SCHEDULED, PlatformPost.Status.PUBLISHING)


def is_manual_publication(output):
    """Whether a published output was marked as published by hand (``ManualPublication``)."""
    return hasattr(output, "jrc_publication")


@dataclass(frozen=True)
class OutputDate:
    output: PlatformPost
    at: datetime | None
    state: str

    @property
    def label(self):
        return STATE_LABELS[self.state]

    @property
    def published(self):
        return self.state in (PUBLISHED, PUBLISHED_MANUALLY)


def output_date(output):
    """The date and state of one output (published outputs show when they went out)."""
    if output.status == PlatformPost.Status.PUBLISHED:
        manual = is_manual_publication(output)
        at = (output.jrc_publication.published_at if manual else None) or output.published_at
        return OutputDate(output, at or output.publication_timing.at, PUBLISHED_MANUALLY if manual else PUBLISHED)
    timing = output.publication_timing
    if timing.at is None:
        return OutputDate(output, None, UNDATED)
    planned = output.status in _PLANNED_STATUSES or not timing.proposed
    return OutputDate(output, timing.at, PLANNED if planned else PROPOSED)


def content_output_dates(post):
    """Every active output of ``post`` with its date, in the order of the detail tags."""
    outputs = sorted(post.platform_posts.all(), key=lambda output: output.output_sort_key)
    return [output_date(output) for output in outputs]


@dataclass(frozen=True)
class CardDate:
    at: datetime | None
    label: str  # "Proposed", "Planned", "Published" or "Target"
    more: int  # other outputs with a date (the card's "+N")
    dated_outputs: tuple  # every dated output, nearest first (the Ready to publish card lists them)


def card_date(post):
    """The date a board card shows (AK3).

    The nearest unpublished output date and how many other outputs have a date; once everything went
    out, the latest publication; without any output date the content's Target date.
    """
    rows = content_output_dates(post)
    dated = sorted((row for row in rows if row.at), key=lambda row: (row.at, row.state != PLANNED))
    upcoming = [row for row in dated if not row.published]
    if upcoming:
        shown = upcoming[0]
        label = STATE_LABELS[shown.state]
    elif dated:
        shown = max(dated, key=lambda row: row.at)
        label = "Published"
    else:
        target = post.target_timing
        if target.at is None:
            return CardDate(None, "", 0, ())
        return CardDate(target.at, "Target" if target.proposed else "Planned", 0, ())
    return CardDate(shown.at, label, len(dated) - 1, tuple(dated))


def output_stage(output):
    """The stage a calendar chip shows for one output (AK6), not the phase of the whole content.

    Published outputs say how they went out, planned ones that they are planned; before that the
    output's own place in the pipeline (the content's production phase while it is a draft).
    """
    from .models import PipelineStage, PostProduction, ProductionStage
    from .services import _STATUS_TO_STAGE

    status = output.status
    if status == PlatformPost.Status.PUBLISHED:
        manual = is_manual_publication(output)
        return PipelineStage.PUBLISHED, STATE_LABELS[PUBLISHED_MANUALLY if manual else PUBLISHED]
    if status in _PLANNED_STATUSES:
        return PipelineStage.READY, STATE_LABELS[PLANNED]
    if status == PlatformPost.Status.FAILED:
        return PipelineStage.READY, "Failed"
    if status == PlatformPost.Status.DRAFT:
        try:
            stage = output.post.jrc_production.stage
        except PostProduction.DoesNotExist:
            stage = ProductionStage.IDEA
    else:
        stage = _STATUS_TO_STAGE[status]
    return stage, PipelineStage(stage).label
