"""Publication dates shared by detail, approval, boards and calendars."""

from dataclasses import dataclass
from datetime import datetime

from apps.calendar.drag import calendar_output_date
from apps.composer.models import PlatformPost

Status = PlatformPost.Status
NO_DATE = "no_date"
PROPOSED = "proposed"
SCHEDULED_MANUALLY = "scheduled_manually"
STATE_LABELS = {
    NO_DATE: "No date",
    PROPOSED: "Proposed",
    SCHEDULED_MANUALLY: "Scheduled manually",
    Status.SCHEDULED: "Scheduled",
    Status.PUBLISHED: "Published",
}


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
        return self.state == Status.PUBLISHED

    @property
    def recorded_at(self):
        return self.output.manual_schedule_recorded_at if self.state == SCHEDULED_MANUALLY else None

    @property
    def recorded_by(self):
        return self.output.manual_schedule_recorded_by if self.recorded_at else None


def publication_date_state(status, at, *, manual, manually_scheduled=False):
    if status == Status.PUBLISHED:
        return Status.PUBLISHED
    if manually_scheduled:
        return SCHEDULED_MANUALLY
    if not at:
        return NO_DATE
    if not manual and status in (Status.SCHEDULED, Status.PUBLISHING, Status.FAILED):
        return Status.SCHEDULED
    return PROPOSED


def output_date(output):
    at = calendar_output_date(output)
    return OutputDate(
        output,
        at,
        publication_date_state(
            output.status, at, manual=output.is_manual_output, manually_scheduled=output.manually_scheduled
        ),
    )


def content_output_dates(post):
    outputs = sorted(post.platform_posts.all(), key=lambda output: output.output_sort_key)
    return [output_date(output) for output in outputs]


@dataclass(frozen=True)
class CardDate:
    at: datetime | None
    label: str
    more: int
    dated_outputs: tuple[OutputDate, ...]
    formats: list[OutputDate]
    upcoming_at: datetime | None = None


def card_date(post):
    rows = content_output_dates(post)
    dated = tuple(sorted((row for row in rows if row.at), key=lambda row: (row.at, row.state == PROPOSED)))
    upcoming = next((row for row in dated if not row.published), None)
    if upcoming:
        return CardDate(upcoming.at, upcoming.label, len(dated) - 1, dated, rows, upcoming.at)
    if dated and all(row.published for row in rows):
        return CardDate(dated[-1].at, "Published", len(dated) - 1, dated, rows)
    return CardDate(None, "", 0, dated, rows)


def output_stage(output):
    from .models import PipelineStage
    from .services import _STATUS_TO_STAGE

    stage = PipelineStage.IDEA if output.status == Status.DRAFT else _STATUS_TO_STAGE[output.status]
    return stage, output_date(output).label
