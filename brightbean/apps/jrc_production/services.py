from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.utils import timezone

from apps.approvals import services as approvals
from apps.approvals.edits import reviewed_content
from apps.approvals.models import PostComment
from apps.composer.managers import is_pending_content
from apps.composer.models import PlatformPost, Post
from apps.composer.services import (
    children_are_locked,
    require_publishable,
    set_post_proposal,
    sync_post_scheduled_at,
)
from apps.jrc_channels.models import ChannelProfile
from apps.members.access import effective_workspace_membership
from apps.members.note_visibility import note_audience
from apps.members.permissions import (
    can_change_dates,
    can_decide_at_step,
    can_publish_directly,
    can_schedule,
    can_unschedule,
    client_approval_required,
    is_client,
    is_planned,
    release_blocker,
    require_output_date_change,
    review_available,
)

from .models import ContentRename, ManualPublication, PipelineStage, PostProduction, ProductionStage, StageChange

_STATUS_TO_STAGE = {
    "pending_review": PipelineStage.REVIEW,
    "pending_client": PipelineStage.REVIEW,
    "changes_requested": PipelineStage.REVIEW,
    "rejected": PipelineStage.REVIEW,
    "on_hold": PipelineStage.REVIEW,
    "approved": PipelineStage.APPROVED,
    "scheduled": PipelineStage.READY,
    "publishing": PipelineStage.READY,
    "failed": PipelineStage.READY,
    "published": PipelineStage.PUBLISHED,
    "partially_published": PipelineStage.PUBLISHED,
}


def pipeline_stage(post):
    """Derive the eight-stage pipeline from Brightbean's aggregate status (ADR-002 b1)."""
    status = post.status
    if status == PlatformPost.Status.DRAFT:
        try:
            return post.jrc_production.stage
        except PostProduction.DoesNotExist:
            # Existing upstream posts have no extension. Reading must not write data.
            return ProductionStage.IDEA
    return _STATUS_TO_STAGE[status]


# P2-B25 (JRC-28): the detail tab of each phase, in the order the content goes through them.
_WAITING_FOR_APPROVAL = {PlatformPost.Status.PENDING_REVIEW, PlatformPost.Status.PENDING_CLIENT}
_APPROVED_OR_LATER = {PipelineStage.APPROVED, PipelineStage.READY, PipelineStage.PUBLISHED}


def latest_phase_tab(post):
    """The detail tab of the last phase the content has reached (JRC-28).

    A detail opened without a chosen tab (a board card, the calendar) lands where the work is:
    Publish once every output is approved or later, Approval while anything waits for a decision,
    Content  once the whole shotlist is checked off (it has been shot), Shotlist
    while it has shots to do, Script once there is a script, otherwise the Concept. Links to a
    specific tab (Copy link) are not affected.
    """
    from apps.jrc_texts.models import TextDocument, TextVersion

    from .models import ShotlistItem
    from .shotlist import active_items_filter

    if {variant.status for variant in post.platform_posts.all()} & _WAITING_FOR_APPROVAL:
        return "approval"
    if pipeline_stage(post) in _APPROVED_OR_LATER:
        return "publish"
    # The thumbnail line belongs to every shotlist; the content has a shotlist once it has a shot.
    lines = list(post.jrc_shotlist_items.filter(active_items_filter()).values_list("kind", "is_done"))
    if any(kind == ShotlistItem.Kind.ITEM for kind, _done in lines):
        return "content" if all(done for _kind, done in lines) else "shotlist"
    has_script = (
        TextVersion.objects.filter(
            document__post=post, document__kind=TextDocument.Kind.SCRIPT, state=TextVersion.State.FINAL
        )
        .exclude(text="")
        .exists()
    )
    return "script" if has_script else "concept"


MAX_DESCRIPTION = 5000


def initial_stages(membership):
    """Stages new content may start in for this member (P2-B03): the moves ``available_moves`` offers
    a draft its author just created, i.e. any production stage, Review where the workspace has a review
    step and Ready to publish for a planner where drafts may go out. Approved and Published are never
    a starting point: they need an approval or a publication. ``create_content`` still makes the move
    through ``move_content``, so channels and the date are checked by the same rule as on the board.
    """
    if not can_create_content(membership):
        return []
    workspace = membership.workspace
    stages = [ProductionStage.IDEA]
    if membership.effective_permissions.get("move_stage", False):
        stages = list(ProductionStage.values)
        if review_available(workspace):
            stages.append(PipelineStage.REVIEW)
    if can_schedule(membership) and not release_blocker(workspace, PlatformPost.Status.DRAFT, membership):
        stages.append(PipelineStage.READY)
    return stages


MAX_SCRIPT = 50000


def _chosen_outputs(workspace, choices):
    """Enabled channel + format pairs from ``"<account>"`` / ``"<account>:<format>"`` choices, in channel order.

    A bare account means the platform's default format (the older New content page sends those).
    Any choice that is not an enabled channel of this client or a format it offers is refused.
    """
    from apps.composer import output_formats

    choices = [parse_output_choice(value) for value in choices]
    if not choices:
        return []
    try:
        account_ids = [UUID(account_id) for account_id, _ in choices]
    except ValueError:
        raise ValidationError("Choose enabled channels of this client.") from None
    channels = list(
        ChannelProfile.objects.filter(
            social_account__workspace=workspace, social_account_id__in=account_ids, is_enabled=True
        )
        .select_for_update(of=("self",))
        .select_related("social_account")
        .order_by("created_at", "social_account_id")
    )
    # The formats a channel offers are set in its settings (P2-B26).
    by_id = {str(channel.social_account_id): channel.social_account for channel in channels}
    wanted = []
    for account_id, output_format in choices:
        account = by_id.get(account_id)
        if account is None:
            raise ValidationError("Choose enabled channels of this client.")
        output_format = output_format or output_formats.channel_default(account)
        if output_format not in output_formats.channel_formats(account):
            raise ValidationError("Choose a format this channel offers.")
        wanted.append((account.pk, output_format))
    order = {channel.social_account_id: index for index, channel in enumerate(channels)}
    wanted.sort(key=lambda pair: (order[pair[0]], output_formats.format_sort_key(pair[1])))
    return [(by_id[str(account_id)], output_format) for account_id, output_format in wanted]


def output_options(workspace):
    """Enabled channel and format pairs, including formats already present on the content."""
    from apps.composer import output_formats

    options = []
    channels = list(
        ChannelProfile.objects.filter(social_account__workspace=workspace, is_enabled=True)
        .select_related("social_account")
        .order_by("social_account__account_name", "social_account_id")
    )
    group_labels = _channel_labels(channels)
    for channel in channels:
        account = channel.social_account
        for output_format, name in output_formats.channel_formats(account).items():
            options.append(
                {
                    "value": f"{account.pk}:{output_format}",
                    "account": account,
                    "output_format": output_format,
                    "format_name": name,
                    "name": name,
                    "channel_name": account.jrc_channel_name or account.jrc_platform_name,
                    # P2-B25: a channel's group is named by platform and name, unmistakably.
                    "group_label": group_labels[account.pk],
                    "label": f"{account.jrc_platform_name} · {name}",
                }
            )
    return options


@transaction.atomic
def create_content(
    workspace,
    title,
    user,
    *,
    social_account_ids=(),
    description="",
    stage=ProductionStage.IDEA,
    publish_at=None,
    script="",
    shotlist=(),
    pending=False,
):
    """Create content with only explicitly selected enabled outputs (none by default).

    P2-B03: the one creation path of the New content window and the New content page.
    ``social_account_ids`` are output choices, ``"<account>:<format>"`` or a bare account for its
    default format (P2-B23). ``description`` becomes version 1 of the Concept, ``script`` version 1
    of the Script and each ``shotlist`` line one shotlist item (the window's Concept / Script /
    Shotlist tabs). ``stage`` (default Idea) is reached by a move from Idea under the board's rules
    (``initial_stages`` / ``move_content``), so Review needs a channel and Ready a planner, a channel
    and a future ``publish_at``. For the other stages ``publish_at`` is stored as the proposed
    publication date. Nothing is saved when any step fails.
    """
    from apps.composer.services import add_platform_post, create_post

    membership = content_membership(workspace, user)
    if not can_create_content(membership):
        raise PermissionDenied("You cannot create content for this client.")
    title = title.strip()
    if not title:
        raise ValidationError("Enter a content title.")
    Post(workspace=workspace, title=title, author=user).full_clean()
    description = (description or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(description) > MAX_DESCRIPTION:
        raise ValidationError(f"Keep the description under {MAX_DESCRIPTION:,} characters.")
    script = (script or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(script) > MAX_SCRIPT:
        raise ValidationError(f"Keep the script under {MAX_SCRIPT:,} characters.")
    shotlist = [line.strip() for line in shotlist if line.strip()]
    if (script or shotlist) and not membership.effective_permissions.get("create_posts", False):
        # Clients start content with a concept; scripts and shotlists are team work (can_edit_text).
        raise ValidationError("Your role can start content with a concept only. Leave the script and shotlist empty.")
    stage = stage or ProductionStage.IDEA
    if stage not in initial_stages(membership):
        raise ValidationError("Choose a stage this content can start in.")
    if publish_at is not None and timezone.is_naive(publish_at):
        raise ValidationError("Choose a valid publication date and time.")
    outputs = _chosen_outputs(workspace, social_account_ids)
    post = create_post(
        workspace=workspace,
        title=title,
        author=user,
        caption="",
        social_accounts=[],
        proposed_publish_at=None if stage == PipelineStage.READY and not pending else publish_at,
    )
    production = PostProduction.objects.create(
        post=post,
        stage=stage if pending and stage in ProductionStage.values else ProductionStage.IDEA,
        stage_changed_by=user,
        pending_creation=pending,
        pending_stage=stage if pending and stage not in ProductionStage.values else "",
    )
    post.jrc_production = production
    for account, output_format in outputs:
        add_platform_post(post, account, output_format=output_format)
    if description:
        from apps.jrc_texts.services import create_initial_concept

        create_initial_concept(post, user, description)
    if script:
        from apps.jrc_texts.services import create_document, plain_text_to_content

        create_document(post.pk, user, kind="script", content=plain_text_to_content(script))
    if shotlist:
        from .shotlist import add_initial_items

        add_initial_items(post, user, shotlist)
    if not pending and stage != ProductionStage.IDEA:
        try:
            post = move_content(
                post,
                stage,
                user,
                expected_stage=ProductionStage.IDEA,
                scheduled_at=publish_at if stage == PipelineStage.READY else None,
            )
        except PermissionDenied as exc:
            raise ValidationError(str(exc) or "You cannot start content in this stage.") from exc
    return post


def can_rename_content(post, membership):
    """Renaming is editing the content: your own with create rights, someone else's with edit-others rights."""
    permissions = membership.effective_permissions
    return permissions.get("create_posts", False) and (
        post.author_id == membership.user_id or permissions.get("edit_others_posts", False)
    )


def record_title_change(post, old_title, user):
    """History row for a title written by another path (composer, REST PATCH); no-op when unchanged."""
    if old_title is not None and old_title != post.title:
        ContentRename.objects.create(post=post, old_title=old_title, new_title=post.title, user=user)


def rename_content(post, title, user):
    """Change the content title (P1-B38): checked, written to History and, where the title goes out, re-reviewed.

    The title is what a channel without its own title publishes, so it is reviewed content: the change
    goes through ``approvals.edits`` like every other edit and sends approved copies back to review in
    the modes that require approval. Returns the copies sent back to review, or ``None`` (nothing written)
    when the name is unchanged.
    """
    from apps.approvals.edits import return_edited_to_review, reviewed_content

    with transaction.atomic():
        locked = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
        membership = content_membership(locked.workspace, user)
        if not can_rename_content(locked, membership):
            raise PermissionDenied("You cannot rename this content.")
        # The snapshot locks the copies (publisher's order, P1-B37) before their state is read.
        before = reviewed_content(locked)
        if children_are_locked(locked.platform_posts.only("id", "status")):
            raise ValidationError("This content has already published and can't be renamed.")
        title = (title or "").strip()
        if not title:
            raise ValidationError("Enter a content title.")
        Post(workspace=locked.workspace, title=title, author=locked.author).full_clean()
        if title == locked.title:
            return None
        old_title = locked.title
        locked.title = title
        locked.save(update_fields=["title", "updated_at"])
        ContentRename.objects.create(post=locked, old_title=old_title, new_title=title, user=user)
        return return_edited_to_review(locked, before)


def can_manage_channels(post, membership):
    permissions = membership.effective_permissions
    return permissions.get("create_posts", False) and (
        post.author_id == membership.user_id or permissions.get("edit_others_posts", False)
    )


def _lock_channel_content(post, user):
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    membership = content_membership(post.workspace, user)
    if not can_manage_channels(post, membership):
        raise PermissionDenied("You cannot change channels for this content.")
    if post.platform_posts.exclude(status="draft").exists():
        raise ValidationError("Move this content back to Editing before changing channels.")
    return post


@transaction.atomic
def add_content_channel(post, account_id, user, output_format="", *, allow_duplicate=True):
    """Add an output using the configured default when the format is omitted."""
    from apps.composer import output_formats
    from apps.composer.services import add_platform_post

    post = _lock_channel_content(post, user)
    channel = (
        ChannelProfile.objects.select_for_update(of=("self",))
        .select_related("social_account")
        .filter(social_account__workspace=post.workspace, is_enabled=True, social_account_id=account_id)
        .first()
    )
    if channel is None:
        raise ValidationError("Choose an enabled channel of this client.")
    output_format = output_format or output_formats.channel_default(channel.social_account)
    if output_format not in output_formats.channel_formats(channel.social_account):
        raise ValidationError("Choose a format this channel offers.")
    if not allow_duplicate:
        existing = (
            post.platform_posts.filter(social_account_id=account_id, output_format=output_format)
            .order_by("output_number")
            .first()
        )
        if existing is not None:
            return existing
    from apps.calendar.services import queue_entries_of

    channel_outputs = list(post.platform_posts.filter(social_account_id=account_id)[:2])
    if len(channel_outputs) == 1:
        prior = channel_outputs[0]
        queue_entries_of(prior).filter(platform_post__isnull=True).update(platform_post=prior)
    first_output = not post.platform_posts.exists()
    variant = add_platform_post(post, channel.social_account, output_format=output_format)
    if first_output:
        from .shotlist import adopt_unformatted_shotlist

        adopt_unformatted_shotlist(post, variant)
    post.save(update_fields=["updated_at"])
    return variant


def _channel_labels(channels):
    """One unmistakable name per channel for the output field (P2-B25): platform and channel name
    ("Instagram · Ella", a custom channel by its own name), with the handle or a short ID where two
    channels would otherwise read the same."""
    from collections import Counter

    accounts = {channel.social_account_id: channel.social_account for channel in channels}
    base = {pk: account.jrc_channel_title for pk, account in accounts.items()}
    repeated = Counter(base.values())
    labels = {
        pk: f"{label} · {accounts[pk].account_handle}" if repeated[label] > 1 and accounts[pk].account_handle else label
        for pk, label in base.items()
    }
    # Still the same (no handle, or the same handle): the start of the channel's ID tells them apart.
    repeated = Counter(labels.values())
    return {pk: f"{label} · {str(pk)[:8]}" if repeated[label] > 1 else label for pk, label in labels.items()}


def addable_outputs(post):
    return output_options(post.workspace)


@transaction.atomic
def rename_output(post, output_id, user, name, *, membership=None):
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    real_membership = content_membership(post.workspace, user)
    if not can_manage_channels(post, real_membership) or (
        membership is not None and not can_manage_channels(post, membership)
    ):
        raise PermissionDenied("You cannot rename outputs for this content.")
    try:
        output = post.platform_posts.get(pk=output_id)
    except (PlatformPost.DoesNotExist, ValidationError):
        raise ValidationError("Choose an output of this content.") from None
    name = (name or "").strip()
    if len(name) > 100:
        raise ValidationError("Keep the output name under 100 characters.")
    output.output_name = name
    output.save(update_fields=["output_name", "updated_at"])
    post.save(update_fields=["updated_at"])
    return output


def parse_output_choice(value):
    """``"<account id>:<format>"`` from the output tag form; a bare account id means the default format."""
    account_id, _, output_format = str(value or "").partition(":")
    return account_id, output_format


@transaction.atomic
def remove_content_channel(post, platform_post_id, user):
    """Move one output to Trash (JR detail and REST), preserving content and saved work."""
    from .trash import trash_output

    variant = PlatformPost.objects.filter(pk=platform_post_id, post=post).first()
    if variant is None:
        raise ValidationError("Choose a channel of this content.")
    return trash_output(variant, user)


def content_membership(workspace, user):
    if not user or not user.is_authenticated or not user.is_active:
        raise PermissionDenied("Sign in to access content.")
    membership = effective_workspace_membership(user, workspace)
    if membership is None or membership.workspace.is_archived:
        raise PermissionDenied("You do not have access to this client.")
    return membership


def can_create_content(membership):
    return membership.effective_permissions.get("create_content", False)


def can_decide(post, membership, statuses=None, *, approving=False, requesting_changes=False):
    """May this member approve or request changes right now (F7-B02)?

    One rule for both decisions, used by ``available_moves`` and the Approval card. Single-stage
    workspaces let team members with ``approve_posts`` decide on content in review. In the two-stage
    mode (internal, then client) the team decides while the content waits for the team and the
    client only after the team has approved it. ``approving``: the question is about approving; an
    organization owner/admin may also approve the client's step on behalf of the client (P2-B30).
    """
    if statuses is None:
        statuses = {pp.status for pp in post.platform_posts.all()}
    from apps.members.permissions import can_decide_at_step

    if not statuses or not statuses <= {"pending_review", "pending_client", "approved"}:
        return False
    pending = statuses - {"approved"}
    return bool(pending) and all(
        can_decide_at_step(membership, step, approving=approving, requesting_changes=requesting_changes)
        for step in pending
    )


# P2-B23 (JRC-6): one rule says both whether a move is offered and, when it is not, why. Each
# refusal names the cause and what to do about it; ``available_moves`` lists the stages without one.
_IN_REVIEW = {"pending_review", "pending_client", "on_hold"}
_WENT_OUT = {"publishing", "published", "partially_published", "failed"}
_BACK_TO_EDITING = {"changes_requested", "rejected", "approved", "scheduled"}


def _role_name(membership):
    custom = getattr(membership, "custom_role", None)
    if custom is not None:
        return custom.name
    return (getattr(membership, "workspace_role", "") or "member").replace("_", " ")


def _person(user):
    return getattr(user, "display_name", "") or "its author"


class _MoveFacts:
    """What the move rule reads about one content and one member, read once for all eight stages."""

    def __init__(self, post, membership):
        self.post = post
        self.membership = membership
        self.children = list(post.platform_posts.all())
        self.statuses = {pp.status for pp in self.children}
        self.stage = pipeline_stage(post)
        permissions = membership.effective_permissions
        self.may_create = permissions.get("create_posts", False) or is_client(membership)
        self.may_move = permissions.get("move_stage", False)
        self.can_edit = self.may_create and (
            post.author_id == membership.user_id or permissions.get("edit_others_posts", False)
        )
        self.planned_locked = any(is_planned(pp) for pp in self.children) and not can_unschedule(membership, post)

    def allowed(self, stage):
        """The transitions the service authorizes (formerly the body of ``available_moves``)."""
        statuses, children, can_edit = self.statuses, self.children, self.can_edit
        if (stage in ProductionStage.values or stage == PipelineStage.REVIEW) and not self.may_move:
            return False
        if stage in ProductionStage.values:
            if self.planned_locked:
                # P1-B36: back to a production stage turns planned copies into drafts (their time
                # dropped); only a planner may take content out of the plan.
                return False
            if can_edit and statuses <= {"draft"} and stage != self.stage:
                return True
            # Content that left production returns through Editing (changes requested, rejected,
            # approved or planned content).
            return (
                stage == ProductionStage.EDITING
                and bool(children)
                and can_edit
                and statuses <= {"draft", *_BACK_TO_EDITING}
                and bool(statuses & _BACK_TO_EDITING)
            )
        if stage == PipelineStage.REVIEW:
            # P1-B32: no review step in "No approvals" (the same rule refuses it in the service).
            return (
                bool(children)
                and can_edit
                and statuses <= {"draft", "changes_requested", "rejected"}
                and review_available(self.post.workspace)
            )
        if stage == PipelineStage.APPROVED:
            return can_decide(self.post, self.membership, statuses, approving=True)
        if stage == PipelineStage.READY:
            # P1-B27: Ready (planned) straight from a draft only where the approval mode allows it.
            return (
                bool(children)
                and can_schedule(self.membership)
                and statuses <= {"draft", "approved"}
                and not any(release_blocker(self.post.workspace, status, self.membership) for status in statuses)
            )
        return False


def _went_out_refusal(statuses):
    if "publishing" in statuses:
        return "It is being published right now. Wait until publishing finishes, then check it on its Publish tab."
    if statuses & {"published", "partially_published"}:
        return "It has already been published, so it cannot move back. Published content stays in Published."
    return (
        "Its publication failed. Open the content and plan the publication again, "
        "or mark it as published on its Publish tab."
    )


def _waiting_refusal(facts, *, target):
    """Content waiting for a decision: who decides now and what follows."""
    statuses, membership = facts.statuses, facts.membership
    if "on_hold" in statuses:
        return "It is on hold at the client's request. It can move again once the client continues the review."
    step = "pending_client" if "pending_client" in statuses else "pending_review"
    waiting_for = "the client's approval" if step == "pending_client" else "approval by the team"
    if target == PipelineStage.REVIEW:
        return f"It is already in Review, waiting for {waiting_for}."
    if can_decide_at_step(membership, step):
        action = "Approve it, or request changes on its Approval tab"
    elif can_decide_at_step(membership, step, approving=True):
        # P2-B30: an organization owner/admin approves on behalf of the client; changes stay the client's.
        action = "You can approve it for the client on its Approval tab; only the client can request changes"
    elif step == "pending_client" and client_approval_required(facts.post.workspace):
        action = "Only the client can approve it or request changes now"
    else:
        action = "Ask someone who approves for the team (an owner or a manager) to approve it or request changes"
    return (
        f"It is waiting for {waiting_for}. {action}. After a change request it goes back to Editing, "
        "and from there it can move to any production stage."
    )


def _decision_refusal(facts):
    """Why this member may not approve now."""
    statuses, membership = facts.statuses, facts.membership
    if getattr(membership, "workspace_role", "") == "viewer" or not membership.effective_permissions.get(
        "approve_posts", False
    ):
        return (
            f"Your role ({_role_name(membership)}) cannot approve content. "
            "Approvals are made by owners, managers and, at the client step, the client."
        )
    if not facts.children:
        return "Add a channel and send the content to Review first. Only content waiting for approval can be approved."
    if statuses <= {"approved"}:
        return "It is already approved."
    if statuses & _WENT_OUT:
        return _went_out_refusal(statuses)
    if "scheduled" in statuses:
        return "It is already planned for publication."
    if "on_hold" in statuses:
        return _waiting_refusal(facts, target=PipelineStage.APPROVED)
    if not statuses <= {"pending_review", "pending_client", "approved"}:
        if not review_available(facts.post.workspace):
            return "This client works without approvals, so nothing needs approving. Move it to Ready to publish."
        return "Send it to Review first. Only content waiting for approval can be approved."
    if "pending_client" in statuses and client_approval_required(facts.post.workspace):
        return "The team has approved it. Now it waits for the client's approval, which only the client can give."
    return (
        "It is waiting for approval by the team first. The client approves after the team, and you will be asked then."
    )


def _move_refusal(facts, stage):
    if facts.allowed(stage):
        return ""
    statuses, membership = facts.statuses, facts.membership
    label = PipelineStage(stage).label
    if stage == PipelineStage.PUBLISHED:
        return (
            "Content gets to Published when it is marked as published on its Publish tab "
            "(or published automatically). Moving it there by hand is not possible."
        )
    if stage == PipelineStage.APPROVED:
        return _decision_refusal(facts)
    if stage == facts.stage and stage != PipelineStage.REVIEW:
        return f"It is already in {label}."
    if stage == PipelineStage.READY:
        if not facts.children:
            return "Add a channel first. Only content with a channel can be planned for publication."
        if not can_schedule(membership):
            return (
                f"Your role ({_role_name(membership)}) cannot plan publications. "
                "Owners and managers move content to Ready to publish."
            )
        if statuses & _WENT_OUT:
            return _went_out_refusal(statuses)
        for status in sorted(statuses):
            reason = release_blocker(facts.post.workspace, status, membership)
            if reason:
                hint = " Drag it to Approved to send it for approval." if status == "draft" else ""
                return f"It cannot be planned yet. {reason}{hint}"
        if "scheduled" in statuses:
            return "Part of it is already planned. Plan the remaining outputs or change the dates on its Publish tab."
        return "It cannot be planned from its current state. Open the content and check its outputs."
    # Production stages and Review need the right to edit this content.
    if not facts.may_create:
        return (
            f"Your role ({_role_name(membership)}) can view content but not change it. "
            "Ask an owner or a manager for a role that can edit content."
        )
    if not facts.may_move:
        return f"Your role ({_role_name(membership)}) cannot move content between stages."
    if not facts.can_edit:
        return (
            f"Only {_person(facts.post.author)} (the author) or someone who may edit other people's content "
            "(an owner, a manager or an editor) can move it."
        )
    if stage == PipelineStage.REVIEW:
        if not review_available(facts.post.workspace):
            return (
                "This client works without approvals, so there is no Review step. "
                "Move it to Ready to publish when it is done."
            )
        if not facts.children:
            return "Add a channel before moving content to Review or later stages."
    if statuses & _WENT_OUT:
        return _went_out_refusal(statuses)
    if statuses & _IN_REVIEW:
        return _waiting_refusal(facts, target=stage)
    if stage in ProductionStage.values and facts.planned_locked:
        return (
            "It is planned for publication. Only someone who may plan publications (an owner or a manager) "
            "can take it out of the plan and back to production."
        )
    if stage == PipelineStage.REVIEW and statuses & {"approved", "scheduled"}:
        return "It is already approved. To have it reviewed again, move it back to Editing first."
    if stage in ProductionStage.values and statuses & _BACK_TO_EDITING:
        if "changes_requested" in statuses:
            cause = "Changes were requested, so it"
        elif "rejected" in statuses:
            cause = "It was rejected, so it"
        elif "scheduled" in statuses:
            cause = "It is planned for publication, so it"
        else:
            cause = "It is approved, so it"
        return f"{cause} goes back to Editing first. Move it to Editing, then on to {label}."
    return f"It cannot move to {label} from {PipelineStage(facts.stage).label}."


def move_refusal(post, membership, stage):
    """Why ``membership`` may not move ``post`` to ``stage`` now, as a sentence with advice; "" when it may.

    The same rule as ``available_moves`` (both read ``_MoveFacts.allowed``), used by the board, the
    content detail, REST and MCP to explain a refused move instead of a general "not allowed".
    """
    if stage not in PipelineStage.values:
        return "Choose a valid stage."
    return _move_refusal(_MoveFacts(post, membership), stage)


def script_drop_refusal(post, membership):
    """A board drop may take editable, planned content straight back to Script."""
    facts = _MoveFacts(post, membership)
    dated = any(copy.publication_timing.at for copy in facts.children)
    if (
        (dated or "scheduled" in facts.statuses)
        and facts.can_edit
        and facts.may_move
        and not facts.planned_locked
        and facts.statuses <= {"draft", *_BACK_TO_EDITING}
    ):
        if dated and not can_change_dates(membership, post, output=True):
            return "You do not have permission to clear these outputs' publication dates."
        return ""
    return _move_refusal(facts, PipelineStage.SCRIPT)


def move_alternative(post, membership, target):
    """Offer the next relevant stage, if the same move rules allow it now."""
    facts = _MoveFacts(post, membership)
    statuses = facts.statuses
    editing = PipelineStage.EDITING
    ready = PipelineStage.READY
    review = PipelineStage.REVIEW
    approved = PipelineStage.APPROVED
    if not facts.children or statuses & _WENT_OUT or "on_hold" in statuses:
        return None
    if target == PipelineStage.PUBLISHED:
        choices = (
            (ready, "Publication can be planned first and marked as published on the Publish tab."),
            (review, "It can go through Review before publication."),
        )
    elif target in {review, approved} and not review_available(post.workspace):
        choices = ((ready, "This client works without approvals. You can plan the publication directly."),)
    elif target == approved:
        choices = ((review, "It needs to go through Review before it can be approved."),)
    elif target == ready and can_schedule(membership):
        choices = ((review, "It needs approval before it can be planned."),)
    elif (target == review and statuses & {"approved", "scheduled"}) or (
        target in ProductionStage.values and statuses & _BACK_TO_EDITING
    ):
        if any(is_planned(copy) for copy in facts.children):
            explanation = "This content is already planned for publication. Moving to Editing removes the current publication schedule."
        elif "changes_requested" in statuses:
            explanation = "Changes were requested during review. Editing is where work resumes."
        elif "rejected" in statuses:
            explanation = "This content was rejected during review. Editing is where work resumes."
        else:
            explanation = "This content is already approved. To work on it again, it first returns to Editing."
        choices = ((editing, explanation),)
    else:
        choices = ()
    for stage, explanation in choices:
        if stage != target and stage != facts.stage and facts.allowed(stage):
            return {
                "stage": stage,
                "label": stage.label,
                "explanation": explanation,
            }
    return None


def available_moves(post, membership):
    """Offer exactly the transitions the service will authorize for this snapshot."""
    facts = _MoveFacts(post, membership)
    return [stage for stage in PipelineStage.values if facts.allowed(stage)]


# Channel copies that may still be planned or marked as published; the approval workflow decides
# which of them may go out now (``release_blocker``).
_UNPUBLISHED = {PlatformPost.Status.DRAFT, PlatformPost.Status.APPROVED, PlatformPost.Status.SCHEDULED}


def publication_blocker(child, membership):
    """Why this channel copy may not be planned or marked as published by ``membership`` now, or "" (P1-B27).

    P2-B49 (JRC-78): a member who may publish directly is not held back by the approval a draft
    would otherwise need (``release_blocker``).
    """
    reason = release_blocker(child.post.workspace, child.status, membership)
    if reason:
        return reason
    if child.status not in _UNPUBLISHED:
        return "It was already published."
    return ""


def posting_slot_blocker(child, membership):
    reason = publication_blocker(child, membership)
    if reason or child.is_manual_output:
        return reason
    if child.social_account.needs_reconnect:
        return "Reconnect this channel before scheduling an output."
    try:
        require_publishable(child)
    except ValueError as exc:
        return str(exc)
    return ""


def require_created(post):
    if is_pending_content(post):
        raise PermissionDenied("Create the content first.")


@transaction.atomic
def request_content_changes(post, user, comment, *, expected_stage):
    """Send content in review back to the team with a required comment (F7-B02).

    Same authorization as approving (``can_decide``). The decision itself, its history record
    and the notification to the author come from Brightbean's ``request_changes``; the pipeline
    stage stays Review until the team resubmits.
    """
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    require_created(post)
    membership = content_membership(post.workspace, user)
    children = list(post.platform_posts.select_for_update(of=("self",)).order_by("pk"))
    if pipeline_stage(post) != expected_stage:
        raise ValidationError("This content changed. Refresh the page and try again.")
    if not membership.effective_permissions.get("request_changes", False):
        raise PermissionDenied("You cannot request changes for this content.")
    statuses = {pp.status for pp in children}
    if not statuses & {"pending_review", "pending_client"}:
        raise ValidationError("This content is not waiting for a decision.")
    if not can_decide(post, membership, statuses, requesting_changes=True):
        raise PermissionDenied("You cannot request changes at this step.")
    comment = (comment or "").strip()
    if not comment:
        raise ValidationError("Tell the team what to change before sending the request.")
    if len(comment) > 5000:
        raise ValidationError("Keep the request under 5,000 characters.")
    approvals.request_changes(post, user, post.workspace, comment)
    # P1-B19: keep feedback in the shared discussion as well as the decision log.
    # The approval service already notifies its recipients: creating the comment
    # directly avoids a second client-comment or mention notification.
    PostComment.objects.create(post=post, author=user, body=comment, visibility=PostComment.Visibility.EXTERNAL)
    post.refresh_from_db()
    return post


def may_decide_output(output, membership, *, approving=False, requesting_changes=False):
    """May this member approve (``approving``) or request changes on this one output now (P2-B49, JRC-89)?

    The per-output form of ``can_decide``: the output waits for a decision and the member decides at
    its step (``can_decide_at_step``: the team in review, the client at the client step of the
    two-stage mode, an organization owner/admin also approves the client's step for the client).
    """
    return (
        output.status in _WAITING_FOR_APPROVAL
        and membership is not None
        and output.social_account.workspace_id == membership.workspace_id
        and can_decide_at_step(membership, output.status, approving=approving, requesting_changes=requesting_changes)
    )


def lock_review_outputs(post):
    """Read active review outputs, including disabled channels, under the same locks as their editors."""
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    outputs = list(
        post.platform_posts.filter(social_account__workspace_id=post.workspace_id)
        .select_related("social_account__jrc_channel")
        .select_for_update(of=("self",))
        .order_by("pk")
    )
    return post, outputs


def approval_thumbnails(outputs):
    from apps.jrc_thumbnails.models import ChannelThumbnail
    from apps.jrc_thumbnails.services import latest_versions

    current = {}
    for thumbnail in latest_versions(ChannelThumbnail.objects.filter(platform_post__in=outputs)):
        current.setdefault(thumbnail.platform_post_id, thumbnail)
    return current


def approval_revisions(post, outputs, thumbnails):
    """Fingerprint the publication snapshot and review step while the content is locked."""
    from apps.jrc_video.downloads import channel_captions
    from apps.publisher.media import ordered_attachments, publishing_artwork, publishing_attachments
    from providers import is_video_only

    snapshot = reviewed_content(post)
    captions = channel_captions([output for output in outputs if output.is_manual_output])
    attachments = ordered_attachments(post) if any(not output.is_manual_output for output in outputs) else []
    encoder = DjangoJSONEncoder(separators=(",", ":"))
    revisions = {}
    for output in outputs:
        if output.is_manual_output:
            media = (
                captions[output.pk],
                thumbnails[output.pk].pk if output.pk in thumbnails else None,
            )
        else:
            media = (
                [
                    (row.media_asset_id, row.media_asset.file.name, row.media_asset.media_type)
                    for row in publishing_attachments(attachments, video_only=is_video_only(output.platform))
                ],
                [
                    (field, asset.pk, asset.file.name)
                    for field, _, asset in publishing_artwork(post, output.platform_extra or {})
                ],
            )
        revision = (
            output.pk,
            output.status,
            output.updated_at.isoformat(),
            post.workspace.approval_workflow_mode,
            output.social_account_id,
            output.output_format,
            snapshot.shared,
            snapshot.copies[output.pk],
            media,
        )
        revisions[output.pk] = sha256(encoder.encode(revision).encode()).hexdigest()
    return revisions


def _lock_for_decision(post, user, permission="approve_posts"):
    post, children = lock_review_outputs(post)
    require_created(post)
    membership = content_membership(post.workspace, user)
    if not membership.effective_permissions.get(permission, False) or membership.workspace_role == "viewer":
        if permission == "request_changes":
            raise PermissionDenied("You do not have permission to request changes.")
        raise PermissionDenied(
            f"Your role ({_role_name(membership)}) cannot approve content. "
            "Approvals are made by owners, managers and, at the client step, the client."
        )
    return post, membership, children


def _record_stage(post, previous, user):
    post.refresh_from_db()
    current = pipeline_stage(post)
    if current != previous:
        StageChange.objects.create(
            post=post, from_stage=previous, to_stage=current, user=user, **note_audience(post.workspace, user)
        )
    return post


def _output_refusal(output, membership, *, approving):
    """Why this member may not decide on this output now (``may_decide_output`` said no)."""
    two_stage = client_approval_required(output.post.workspace)
    if output.status == "pending_client" and two_stage:
        if approving:
            return "The team has approved it. Now it waits for the client's approval, which only the client can give."
        return "Only the client can request changes at the client's step."
    if membership.workspace_role == "client":
        if two_stage:
            return "The team is checking it first. You will be asked to approve after that."
        return "This client works with approval by the team only, so the team decides on it."
    return "You cannot decide on this output at its current step."


@transaction.atomic
def decide_output(post, platform_post_id, user, decision, *, expected_status, expected_revision, comment=""):
    """Approve one output or ask for changes on it from the Approval tab (P2-B49, JRC-89).

    The same rules, permissions, records and notifications as deciding the whole content
    (``approvals.approve_post`` / ``approvals.request_changes`` with one copy); only the place differs.
    A decision only applies to the publication snapshot and step shown on the page.
    """
    if decision not in {"approve", "request_changes"}:
        raise ValidationError("Choose Approve or Request changes.")
    approving = decision == "approve"
    permission = "approve_posts" if approving else "request_changes"
    post, membership, children = _lock_for_decision(post, user, permission)
    output = next((child for child in children if str(child.pk) == str(platform_post_id)), None)
    if output is None:
        raise ValidationError("Choose an output of this content.")
    if output.status != expected_status:
        raise ValidationError("This output changed. Refresh the page and try again.")
    if output.status not in _WAITING_FOR_APPROVAL:
        raise ValidationError("This output is not waiting for a decision.")
    if not may_decide_output(output, membership, approving=approving, requesting_changes=not approving):
        raise PermissionDenied(_output_refusal(output, membership, approving=approving))
    if not expected_revision:
        raise ValidationError("Refresh the Approval tab and try again.")
    revisions = approval_revisions(post, [output], approval_thumbnails([output]))
    if revisions[output.pk] != expected_revision:
        raise ValidationError("This output changed. Refresh the page and try again.")
    comment = (comment or "").strip()
    if len(comment) > 5000:
        raise ValidationError("Keep the comment under 5,000 characters.")
    previous = pipeline_stage(post)
    if approving:
        approvals.approve_post(output, user, post.workspace, comment=comment)
    else:
        if not comment:
            raise ValidationError("Tell the team what to change before sending the request.")
        approvals.request_changes(output, user, post.workspace, comment)
        # P1-B19: the request stays in the shared Discussion too (the approval service notifies).
        body = f"{output.output_title}: {comment}" if len(children) > 1 else comment
        PostComment.objects.create(post=post, author=user, body=body, visibility=PostComment.Visibility.EXTERNAL)
    _record_stage(post, previous, user)
    output.refresh_from_db()
    return output


@transaction.atomic
def approve_all_outputs(post, user, *, expected):
    """Approve every output of the content waiting for this member's approval (P2-B49, "Approve all").

    ``expected``: ``{output id: revision}`` of the outputs the page offered. When any reviewed content
    or the set of pending outputs changes, the member must look again before approving.
    """
    post, membership, children = _lock_for_decision(post, user)
    waiting = [child for child in children if may_decide_output(child, membership, approving=True)]
    if not waiting:
        raise ValidationError("Nothing is waiting for your approval.")
    revisions = approval_revisions(post, waiting, approval_thumbnails(waiting))
    if {str(key): value for key, value in revisions.items()} != {str(key): value for key, value in expected.items()}:
        raise ValidationError("The outputs waiting for approval changed. Refresh the page and try again.")
    previous = pipeline_stage(post)
    approvals.approve_post(waiting, user, post.workspace)
    _record_stage(post, previous, user)
    return PlatformPost.objects.filter(pk__in=[child.pk for child in waiting]).order_by("pk")


def may_resubmit_output(output, membership):
    from apps.jrc_texts.services import can_edit_text

    return (
        output.status in {"draft", "changes_requested", "rejected"}
        and membership.workspace_role != "viewer"
        and review_available(membership.workspace)
        and membership.effective_permissions.get("move_stage", False)
        and can_edit_text(output.post, membership)
    )


@transaction.atomic
def resubmit_output(post, platform_post_id, user, *, expected_status):
    """Send one draft or returned output to review and record the appropriate action."""
    post, outputs = lock_review_outputs(post)
    require_created(post)
    membership = content_membership(post.workspace, user)
    output = next((child for child in outputs if str(child.pk) == str(platform_post_id)), None)
    if output is None:
        raise ValidationError("Choose an output of this content.")
    if output.status != expected_status:
        raise ValidationError("This output changed. Refresh the page and try again.")
    if not may_resubmit_output(output, membership):
        raise PermissionDenied("You cannot send this output to review.")
    previous = pipeline_stage(post)
    if output.status == "draft":
        approvals.submit_for_review(output, user, post.workspace)
    else:
        approvals.resubmit_post(output, user, post.workspace)
    _record_stage(post, previous, user)
    return output


@transaction.atomic
def move_content(post, stage, user, *, expected_stage, scheduled_at=None, comment="", script_drop=False):
    """Serialize changes, authorize the actor and delegate editorial decisions to Brightbean."""
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    require_created(post)
    membership = content_membership(post.workspace, user)
    # Copies by primary key after their content: the publisher's lock order (P1-B37).
    children = list(
        post.platform_posts.select_for_update(of=("self",)).select_related("social_account__jrc_channel").order_by("pk")
    )
    previous = pipeline_stage(post)
    if previous != expected_stage:
        raise ValidationError("This content changed. Refresh the board and try again.")
    if stage not in PipelineStage.values:
        raise ValidationError("Choose a valid stage.")
    if not children and stage not in ProductionStage.values:
        raise ValidationError("Add a channel before moving content to Review or later stages.")
    refusal = (
        script_drop_refusal(post, membership)
        if stage == PipelineStage.SCRIPT and script_drop
        else move_refusal(post, membership, stage)
    )
    if refusal:
        raise PermissionDenied(refusal)
    if stage in ProductionStage.values:
        for child in children:
            clear_plan = stage == PipelineStage.SCRIPT and script_drop and child.publication_timing.at
            if child.status != "draft" or clear_plan:
                from apps.composer.services import transition_platform_post

                if clear_plan:
                    child.proposed_publish_at = None
                if child.status != "draft":
                    transition_platform_post(child, "draft")
                elif clear_plan:
                    from apps.calendar.services import queue_entries_of

                    queue_entries_of(child).delete()
                    child.scheduled_at = None
                    child.save(update_fields=["scheduled_at", "proposed_publish_at", "updated_at"])
        if stage == PipelineStage.SCRIPT and script_drop:
            sync_post_scheduled_at(post)
        production, _ = PostProduction.objects.get_or_create(post=post)
        production.stage = stage
        production.stage_changed_at = timezone.now()
        production.stage_changed_by = user
        production.save()
    elif stage == PipelineStage.REVIEW:
        approvals.submit_for_review(post, user, post.workspace)
    elif stage == PipelineStage.APPROVED:
        comment = (comment or "").strip()
        if len(comment) > 5000:
            raise ValidationError("Keep the approval comment under 5,000 characters.")
        approvals.approve_post(post, user, post.workspace, comment=comment)
    elif stage == PipelineStage.READY:
        if scheduled_at is None or timezone.is_naive(scheduled_at) or scheduled_at <= timezone.now():
            raise ValidationError("Choose a future publication date and time.")
        for child in children:
            # Manual JR channels wait in scheduled until a human marks publication.
            # The upstream scheduling service assumes live publishing (publishability
            # of media for automatic providers). Keep its state machine and aggregate
            # scheduling service; the approval workflow was checked by available_moves.
            profile = getattr(child.social_account, "jrc_channel", None)
            if profile is None or not child.is_manual_output:
                raise ValidationError("The board can plan manual channels only.")
            require_output_date_change(membership, child, scheduled_at)
            child.transition_to("scheduled")
            child.scheduled_at = scheduled_at
            child.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "scheduled_at", "updated_at"])
        sync_post_scheduled_at(post)
    post.refresh_from_db()
    current = pipeline_stage(post)
    if current != previous:
        StageChange.objects.create(
            post=post, from_stage=previous, to_stage=current, user=user, **note_audience(post.workspace, user)
        )
    return post


@transaction.atomic
def set_publication_date(post, platform_post_id, user, scheduled_at=None, *, queue=None, revision=None):
    """Plan one output in a posting slot, or set a manual output's date directly."""
    from apps.calendar.drag import date_revision
    from apps.calendar.services import (
        AmbiguousOutputError,
        QueueFullError,
        _lock_channel,
        add_post_next_available,
        queue_entries_of,
    )

    if queue is not None:
        _lock_channel(queue)
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    require_created(post)
    membership = content_membership(post.workspace, user)
    if not can_schedule(membership):
        raise PermissionDenied("You cannot schedule content.")
    child = (
        post.platform_posts.select_for_update(of=("self",))
        .select_related("social_account__jrc_channel")
        .filter(pk=platform_post_id)
        .first()
    )
    if child is None:
        raise ValidationError("Choose a channel of this content.")
    if queue is None:
        require_output_date_change(membership, child, scheduled_at)
        if revision is not None and revision != date_revision(child):
            raise ValidationError("This output's publication date changed. Refresh and try again.")
    profile = getattr(child.social_account, "jrc_channel", None)
    if not getattr(profile, "is_enabled", True):
        raise ValidationError("Choose an enabled channel.")
    if queue is None and not child.is_manual_output:
        raise ValidationError("Choose an enabled manual channel.")
    reason = posting_slot_blocker(child, membership) if queue is not None else publication_blocker(child, membership)
    if reason:
        raise ValidationError(f"This channel cannot be planned yet. {reason}")
    if queue is not None:
        if (
            not queue.is_active
            or queue.workspace_id != post.workspace_id
            or queue.social_account_id != child.social_account_id
        ):
            raise ValidationError("Choose an active posting queue for this output's channel.")
        try:
            entry = add_post_next_available(post, queue, output=child, membership=membership)
        except QueueFullError as exc:
            raise ValidationError("This queue has no open posting slot.") from exc
        except AmbiguousOutputError as exc:
            raise ValidationError(str(exc)) from exc
        scheduled_at = entry.assigned_slot_datetime
    if scheduled_at is None or timezone.is_naive(scheduled_at) or scheduled_at <= timezone.now():
        raise ValidationError("Choose a future publication date and time.")
    previous = pipeline_stage(post)
    if child.status != PlatformPost.Status.SCHEDULED:
        child.transition_to(PlatformPost.Status.SCHEDULED)
    child.scheduled_at = scheduled_at
    child.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "scheduled_at", "updated_at"])
    queue_entries_of(child).update(assigned_slot_datetime=scheduled_at)
    sync_post_scheduled_at(post)
    post.refresh_from_db()
    current = pipeline_stage(post)
    if current != previous:
        StageChange.objects.create(
            post=post, from_stage=previous, to_stage=current, user=user, **note_audience(post.workspace, user)
        )
    return child


@transaction.atomic
def mark_published_manually(post, platform_post_id, user, *, post_url=""):
    """Record a team's manual publication for one approved channel copy."""
    from apps.calendar.services import queue_entries_of

    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    require_created(post)
    membership = content_membership(post.workspace, user)
    if not can_publish_directly(membership):
        raise PermissionDenied("You cannot mark content as published.")
    try:
        child = (
            PlatformPost.objects.select_for_update(of=("self",))
            .select_related("social_account")
            .get(pk=platform_post_id, post=post)
        )
    except (PlatformPost.DoesNotExist, ValueError, TypeError):
        raise ValidationError("Choose a channel of this content.") from None
    if reason := manual_publication_refusal(child, membership):
        raise ValidationError(reason)
    post_url = (post_url or "").strip()
    if post_url:
        parsed = urlsplit(post_url)
        if (
            len(post_url) > 2000
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValidationError("The post link must be a valid HTTPS address.")
    previous = pipeline_stage(post)
    publication = ManualPublication.objects.create(
        platform_post=child, published_by=user, published_at=timezone.now(), post_url=post_url
    )
    child.transition_to(PlatformPost.Status.PUBLISHING)
    child.transition_to(PlatformPost.Status.PUBLISHED)
    child.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "updated_at"])
    queue_entries_of(child).delete()
    from apps.composer.services import sync_post_scheduled_at

    sync_post_scheduled_at(post)
    post.refresh_from_db()
    current = pipeline_stage(post)
    if current != previous:
        StageChange.objects.create(
            post=post, from_stage=previous, to_stage=current, user=user, **note_audience(post.workspace, user)
        )
    return publication


def manual_publication_refusal(child, membership):
    from apps.jrc_video.carousel import items, ready

    if reason := publication_blocker(child, membership):
        return f"This channel cannot be marked as published yet. {reason}"
    if not (child.platform_specific_caption or child.post.caption or "").strip():
        return "Add a caption before marking this content as published."
    if any(not ready(item) for item in items(child)):
        return "Mark a converted video as final before publishing this channel."
    if hasattr(child, "jrc_publication"):
        return "This channel is already marked as published."
    return ""


def may_edit_shared_proposal(post, membership):
    """The detail header edits the content's Target date (P2-B48, JRC-91; formerly the shared proposal).

    Team members need content edit rights. A built-in client with date rights may move
    an existing Target date.
    """
    if not can_change_dates(membership, post):
        return False
    if is_client(membership):
        return post.proposed_publish_at is not None
    return can_rename_content(post, membership)


def shows_target_date(post):
    """The header shows the Target date when it is set, or when the content has no outputs (AK2)."""
    return post.proposed_publish_at is not None or not post.platform_posts.all()


@transaction.atomic
def change_proposed_date(post, proposed_at, user):
    from .models import ContentProposalChange

    locked = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    membership = content_membership(locked.workspace, user)
    if not may_edit_shared_proposal(locked, membership):
        raise PermissionDenied("You cannot change this publication date.")
    if is_client(membership) and proposed_at is None:
        raise ValidationError("Choose a new target date.")
    if proposed_at is not None and timezone.is_naive(proposed_at):
        raise ValidationError("Choose a date and time with a timezone.")
    old_at = locked.proposed_publish_at
    if set_post_proposal(locked, proposed_at):
        ContentProposalChange.objects.create(post=locked, old_at=old_at, new_at=proposed_at, user=user)
        locked.save(update_fields=["proposed_publish_at", "updated_at"])
