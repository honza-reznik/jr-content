# JR Content: přidáno 2026-11-29 (blok P2-B48, JRC-91, JRC-85), AGPL-3.0.
"""Publication dates shared by the detail, board and calendar."""

from dataclasses import dataclass
from datetime import datetime

from apps.calendar.drag import calendar_output_date, manual_publication
from apps.composer.models import PlatformPost

Status = PlatformPost.Status
PROPOSED = "proposed"
PUBLISHED_MANUALLY = "published_manually"
STATE_LABELS = {
    PROPOSED: "Proposed",
    Status.SCHEDULED: "Scheduled",
    Status.PUBLISHED: "Published (automatically)",
    PUBLISHED_MANUALLY: "Published (manually)",
}


@dataclass(frozen=True)
class OutputDate:
    output: PlatformPost
    at: datetime | None
    state: str

    @property
    def label(self):
        return STATE_LABELS.get(self.state) or self.output.get_status_display()

    @property
    def published(self):
        return self.output.status == Status.PUBLISHED


def output_date(output):
    """Show the actual date of publication or the output's own proposed or scheduled date."""
    at = calendar_output_date(output)
    if manual_publication(output):
        state = PUBLISHED_MANUALLY
    elif output.status in (Status.PUBLISHED, Status.PUBLISHING, Status.FAILED):
        state = output.status
    elif output.status == Status.SCHEDULED or output.scheduled_at:
        state = Status.SCHEDULED
    elif output.proposed_publish_at:
        state = PROPOSED
    else:
        state = output.status
    return OutputDate(output, at, state)


def content_output_dates(post):
    """Every active output in the order of the detail tags."""
    outputs = sorted(post.platform_posts.all(), key=lambda output: output.output_sort_key)
    return [output_date(output) for output in outputs]


@dataclass(frozen=True)
class CardDate:
    at: datetime | None
    label: str
    more: int
    dated_outputs: tuple[OutputDate, ...]
    upcoming_at: datetime | None = None


def card_date(post):
    """Choose the date on the card and the independent sort date for Ready to Publish."""
    rows = content_output_dates(post)
    dated = tuple(sorted((row for row in rows if row.at), key=lambda row: (row.at, row.state == PROPOSED)))
    upcoming = next((row for row in dated if not row.published), None)
    if upcoming:
        return CardDate(upcoming.at, upcoming.label, len(dated) - 1, dated, upcoming.at)
    if dated and all(row.published for row in rows):
        return CardDate(dated[-1].at, "Published", len(dated) - 1, dated)
    if dated:
        return CardDate(None, "", 0, dated)
    if not rows and post.scheduled_at:
        return CardDate(post.scheduled_at, "Scheduled", 0, ())
    target = post.target_timing.at
    return CardDate(target, "Target" if target else "", 0, ())


def output_stage(output):
    """Use the same publication state as the detail, with the calendar's stage styling."""
    from .models import PipelineStage
    from .services import _STATUS_TO_STAGE

    row = output_date(output)
    if row.published:
        stage = PipelineStage.PUBLISHED
    elif row.state in (Status.SCHEDULED, Status.PUBLISHING, Status.FAILED):
        stage = PipelineStage.READY
    elif output.status == Status.DRAFT:
        stage = PipelineStage.IDEA
    else:
        stage = _STATUS_TO_STAGE[output.status]
    return stage, row.label
