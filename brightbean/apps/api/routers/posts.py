"""``/api/v1/posts/*`` — create, read, update, schedule, cancel.

Every write path:

1. Enforces HTTP-level rate limits (per-key, per-workspace, global).
2. Replays the response if an idempotency key matches an earlier request.
3. Checks workspace permission via the shared ``@require_permission`` helper.
4. Validates the target ``SocialAccount`` is in the key's allowlist.
5. Checks per-platform 24h quota.
6. Calls the composer service layer (single source of truth for state).
7. Writes an audit log row.
8. Persists the response under the idempotency key if one was passed.

This ordering means an expensive operation (the create) can't run until
both the cheap rate-limit check and the issuer-permission check pass —
defence against spending DB cycles for unauthorized callers.
"""

from __future__ import annotations

import uuid
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from apps.api.limits import check_platform_quota, enforce_http_rate_limits
from apps.api.middleware import (
    claim_idempotency_slot,
    finalize_idempotent_response,
    fingerprint_request,
    log_audit_entry,
    release_idempotent_claim,
)
from apps.api.schemas import (
    CreatePostRequest,
    PostResponse,
    ScheduleRequest,
    UpdatePostRequest,
)
from apps.calendar.drag import change_output_dates, date_target_refusal
from apps.composer.managers import pending_content, prefetch_labeled_outputs
from apps.composer.models import PlatformPost, Post
from apps.composer.services import (
    copies_to_schedule,
    create_post,
    lock_copies,
    media_change_blocker,
    record_title_change,
    sync_post_scheduled_at,
    transition_platform_post,
    usable_media_types,
)
from apps.jrc_production.detail_navigation import channel_enabled
from apps.members.access import effective_workspace_membership
from apps.members.permissions import can_change_dates, require_output_date_change
from apps.social_accounts.models import SocialAccount

router = Router(tags=["posts"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_perm(request: HttpRequest, key: str) -> None:
    """Re-check a workspace permission inside a Ninja route body.

    We can't decorate Ninja routes with ``@require_permission`` because it
    expects a Django view signature; instead we inline the same check
    against the virtual membership shim.
    """
    membership = getattr(request, "workspace_membership", None)
    if membership is None or not membership.effective_permissions.get(key, False):
        raise HttpError(403, f"Permission denied: {key}")


def _require_schedule(request: HttpRequest) -> None:
    """Planning content needs the same right as everywhere else (``can_schedule``, P1-B32)."""
    from apps.members.permissions import can_schedule

    if not can_schedule(getattr(request, "workspace_membership", None)):
        raise HttpError(403, "Permission denied: publish_directly")


def _require_date_change(request, post, *, output=False):
    membership = effective_workspace_membership(request.user, post.workspace)
    if not can_change_dates(membership, post, output=output):
        raise HttpError(403, "Permission denied: change_dates")


def _validate_output_date_target(post, outputs, target):
    if any(not channel_enabled(output.social_account) for output in outputs):
        raise HttpError(422, "Choose an output on an enabled channel.")
    if target is not None and (
        reason := date_target_refusal(outputs, target, timezone.now(), ZoneInfo(post.workspace.effective_timezone))
    ):
        raise HttpError(422, reason)


def _resolve_account(request: HttpRequest, social_account_id: uuid.UUID) -> SocialAccount:
    """Resolve the target account and verify it is in the key's allowlist.

    Defence against confused-deputy attacks: even though the bearer is
    valid, the caller may only act on accounts the issuer explicitly
    listed at issuance time.
    """
    api_key = request.api_key  # type: ignore[attr-defined]  # set by ApiKeyAuth
    allowlist_ids = {sa.id for sa in api_key.social_accounts.all()}
    if social_account_id not in allowlist_ids:
        raise HttpError(403, "SocialAccount is not in this key's allowlist.")
    return SocialAccount.objects.get(id=social_account_id)


def _is_jrc_channel(account: SocialAccount) -> bool:
    """JR Content channels (those with a channel profile) keep captions as saved versions (F6, F9-B01)."""
    return getattr(account, "jrc_channel", None) is not None


def _reject_unversioned_caption(post_id: object = "{id}") -> HttpError:
    return HttpError(
        422,
        "Captions of JR Content channels are saved as versions. Use "
        f"POST /api/v1/posts/{post_id}/captions/{{channel_copy_id}} (see GET /api/v1/posts/{post_id}/captions).",
    )


def _can_view_internal_notes(request: HttpRequest) -> bool:
    """Whether this caller may see a post's team-only ``internal_notes``.

    The composer hides ``internal_notes`` from the ``client`` / ``viewer``
    workspace roles ([views.py](apps/composer/views.py): ``can_view_internal_notes``).
    Those are exactly the builtin roles without ``create_posts`` (see
    ``BUILTIN_ROLE_PERMISSIONS``), so gating visibility on ``create_posts``
    reproduces that rule uniformly for both API keys and OAuth members. Reads
    (`GET /posts/{id}`) aren't otherwise permission-gated, so without this the
    shared serializer would leak notes to any read-capable client/viewer.
    """
    membership = getattr(request, "workspace_membership", None)
    return bool(membership and membership.effective_permissions.get("create_posts", False))


def _post_to_response(request: HttpRequest, post: Post) -> PostResponse:
    return PostResponse.from_post(post, include_internal_notes=_can_view_internal_notes(request))


def _get_workspace_post(request: HttpRequest, post_id: uuid.UUID, *, for_write=False) -> Post:
    """Fetch a Post that belongs to the key's workspace **and** whose every
    ``PlatformPost`` child targets a ``SocialAccount`` in the key's
    allowlist.

    The workspace filter alone is not enough — a key scoped to LinkedIn-A
    could otherwise read or mutate a Post whose only child is for
    Twitter-B in the same workspace if it happened to know the Post UUID.
    The "all children in allowlist" rule (rather than "any child") means
    schedule/cancel/update can freely iterate ``post.platform_posts``
    without us having to scope each operation sub-Post — there is no
    foreign child for them to touch.

    We intentionally don't distinguish "doesn't exist" from "exists in
    another workspace" from "exists but partially out of scope" — all
    three return 404 so the API doesn't leak the existence of foreign
    IDs to a partial-scope bearer.
    """
    post = get_object_or_404(
        Post.objects.exclude(pending_content()).prefetch_related(prefetch_labeled_outputs()),
        id=post_id,
        workspace_id=request.api_key.workspace_id,  # type: ignore[attr-defined]
    )
    allowed_ids = {sa.id for sa in request.api_key.social_accounts.all()}  # type: ignore[attr-defined]
    pp_account_ids = {pp.social_account_id for pp in post.platform_posts.all()}
    # Content without channels is scoped to the workspace; channel copies must all be allowed.
    # Foreign child → leaking even via a read would be a confused-deputy.
    if not pp_account_ids.issubset(allowed_ids):
        raise Http404()
    if for_write:
        from django.core.exceptions import PermissionDenied

        from apps.members.permissions import require_authored_content

        try:
            require_authored_content(
                request.workspace_membership.effective_permissions, request.user.pk, post.author_id
            )
        except PermissionDenied as exc:
            raise HttpError(403, str(exc)) from exc
    return post


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("/", response={201: PostResponse, 200: PostResponse}, summary="Create a draft or scheduled post")
def create(request, payload: CreatePostRequest):
    enforce_http_rate_limits(request, is_write=True)
    _require_perm(request, "create_posts")
    # Scheduling implies "ready to publish without further human review",
    # which is exactly what ``publish_directly`` gates in the composer
    # ([views.py:797](apps/composer/views.py)). The REST API must mirror
    # that contract — a key issued with only ``create_posts`` can park
    # drafts but cannot send them into the publisher's poll loop.
    if payload.action == "schedule":
        _require_schedule(request)

    # ---- Cheap validation runs BEFORE we touch the idempotency table.
    # The motivation: an early failure here (403, 422) would otherwise
    # leave a placeholder claim row that release-on-error has to clean
    # up — and forgetting one release path locks the agent out for 24h.
    # Doing all "can this request possibly succeed?" checks pre-claim
    # keeps the claim/release pair tight and confined to the post-claim
    # path (platform quota + create_post).
    if payload.social_account_id is not None and payload.social_account_ids is not None:
        raise HttpError(422, "Use social_account_id or social_account_ids, not both.")
    account_ids = (
        payload.social_account_ids
        if payload.social_account_ids is not None
        else ([payload.social_account_id] if payload.social_account_id is not None else [])
    )
    if len(set(account_ids)) != len(account_ids):
        raise HttpError(422, "Choose each channel only once.")
    accounts = [_resolve_account(request, account_id) for account_id in account_ids]
    for account in accounts:
        profile = getattr(account, "jrc_channel", None)
        if profile is not None and not profile.is_enabled:
            raise HttpError(422, "Choose an enabled channel.")
    if not accounts and payload.action == "schedule":
        raise HttpError(422, "Add a channel before scheduling content.")
    if payload.action == "schedule" and payload.scheduled_at is None:
        raise HttpError(422, "scheduled_at is required when action='schedule'.")

    # Every override targets an explicitly selected account. JR channel captions
    # still use the versioned caption API, including on multi-channel content.
    platform_overrides: dict = {}
    for ov in payload.platform_overrides:
        # A channel caption without a version would bypass the history (F9-B01).
        if ov.caption is not None and any(_is_jrc_channel(a) for a in accounts if a.pk == ov.social_account_id):
            raise _reject_unversioned_caption()
        if ov.social_account_id not in account_ids:
            raise HttpError(422, "platform_overrides[*].social_account_id must match a selected social_account_id.")
        platform_overrides[ov.social_account_id] = {
            "title": ov.title,
            "caption": ov.caption,
            "first_comment": ov.first_comment,
        }

    # ---- Atomic claim-first idempotency. Three early-out branches
    # before we do *any* mutating work, so concurrent identical retries
    # can never both reach create_post:
    #   replay     — prior request already finished, return its response
    #   in_flight  — a concurrent peer holds the slot, return 409
    #   passthrough/claimed — caller proceeds; only the "claimed" path
    #                         must finalize or release before returning.
    fingerprint = fingerprint_request(request.method or "POST", request.path, payload.dict(by_alias=True))
    # Accept the canonical ``Idempotency-Key`` HTTP header (Stripe-style)
    # in addition to the body field. The header is the industry
    # convention — clients that retry on network timeout typically reuse
    # the header but can't easily re-send the same JSON body — so
    # ignoring it would silently break the "retry-safe" contract Codex
    # review (PR #53) flagged. The body field still wins when both are
    # present, so a deliberate caller can override.
    if payload.proposed_publish_at is not None and (not accounts or payload.action != "draft"):
        raise HttpError(422, "Choose at least one draft output for a proposed publication date.")
    idempotency_key = payload.idempotency_key or request.headers.get("Idempotency-Key") or None
    try:
        disposition, replay_status, replay_body = claim_idempotency_slot(
            api_key=request.api_key,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
        )
    except ValueError as exc:
        raise HttpError(422, str(exc)) from exc
    if disposition == "replay":
        return replay_status, PostResponse.restore_cached_dates(replay_body)
    if disposition == "in_flight":
        raise HttpError(
            409,
            "An identical request with this idempotency_key is still in flight; retry shortly.",
        )

    # Platform-quota check has to be inside the claim window because it
    # depends on database state that other concurrent claims could
    # change. Drafts are excluded from the count inside
    # ``check_platform_quota`` so creating drafts cannot exhaust the
    # platform's posting cap.
    if payload.action == "schedule":
        try:
            for account in accounts:
                check_platform_quota(account)
        except HttpError:
            release_idempotent_claim(api_key=request.api_key, idempotency_key=idempotency_key)
            raise

    # Single try/except covers every step from create_post through
    # finalize_idempotent_response. Codex review found that earlier
    # code committed the Post + PlatformPost via create_post and then
    # built the response / wrote the audit / called finalize OUTSIDE
    # the release path — so a transient DB error during response build
    # or finalize left the idempotency slot wedged in PENDING forever
    # while the work had already succeeded. Folding everything under
    # one ``try / except / release`` closes that window: any exception
    # after the claim releases the slot, the agent can retry, and the
    # retry will reach create_post fresh (or replay if finalize did
    # commit before the failure).
    try:
        post = create_post(
            workspace=request.api_key.workspace,
            social_accounts=accounts,
            caption=payload.caption,
            media_asset_ids=payload.media_asset_ids,
            title=payload.title,
            first_comment=payload.first_comment,
            internal_notes=payload.internal_notes,
            scheduled_at=payload.scheduled_at,
            output_proposed_at=payload.proposed_publish_at,
            author=request.user if not request.user.is_anonymous else None,
            status="scheduled" if payload.action == "schedule" else "draft",
            platform_overrides=platform_overrides,
            membership=getattr(request, "workspace_membership", None),
        )
        body = _post_to_response(request, post)
        status_code = 201
        log_audit_entry(
            request,
            action=f"post.create.{payload.action}",
            target_id=post.id,
            status_code=status_code,
        )
        # ``model_dump(mode='json')`` yields JSON-safe primitives
        # (UUID→str, datetime→ISO-8601 str) so the response_body
        # JSONField round-trips cleanly through psycopg's jsonb adapter.
        finalize_idempotent_response(
            api_key=request.api_key,
            idempotency_key=idempotency_key,
            status_code=status_code,
            body=body.model_dump(mode="json"),
        )
    except ValueError as exc:
        # Use the *effective* idempotency key (header fallback applied)
        # so a header-only client's claim is released too — Codex PR #53
        # round-3 flagged that the previous ``payload.idempotency_key``
        # was None on header-only requests and left the claim wedged in
        # PENDING until the 24h sweep.
        release_idempotent_claim(api_key=request.api_key, idempotency_key=idempotency_key)
        raise HttpError(422, str(exc)) from exc
    except Exception:
        release_idempotent_claim(api_key=request.api_key, idempotency_key=idempotency_key)
        raise
    return status_code, body


@router.get("/{post_id}", response=PostResponse, summary="Read a single post")
def retrieve(request, post_id: uuid.UUID):
    enforce_http_rate_limits(request, is_write=False)
    post = _get_workspace_post(request, post_id)
    log_audit_entry(request, action="post.read", target_id=post.id, status_code=200)
    return _post_to_response(request, post)


@router.patch("/{post_id}", response=PostResponse, summary="Update draft fields")
def update(request, post_id: uuid.UUID, payload: UpdatePostRequest):
    enforce_http_rate_limits(request, is_write=True)
    _require_perm(request, "create_posts")  # mirrors composer's create-or-edit perm
    post = _get_workspace_post(request, post_id, for_write=True)

    # The post-level caption is the starting text of every channel copy of JR Content; once a copy has
    # versions it would change nothing, before that it would move the text without a version (F9-B01).
    if payload.caption is not None and any(_is_jrc_channel(pp.social_account) for pp in post.platform_posts.all()):
        raise _reject_unversioned_caption(post.id)

    changes_proposal = "proposed_publish_at" in payload.model_fields_set
    changes_schedule = payload.scheduled_at is not None
    date_target = payload.scheduled_at if changes_schedule else payload.proposed_publish_at
    if date_target is not None and timezone.is_naive(date_target):
        date_target = timezone.make_aware(date_target, timezone.get_default_timezone())
    proposal_only = changes_proposal and payload.model_fields_set <= {"proposed_publish_at", "output_id"}
    schedule_only = changes_schedule and payload.model_fields_set <= {"scheduled_at", "output_id", "reschedule_all"}
    if changes_proposal and changes_schedule:
        raise HttpError(422, "Send either proposed_publish_at or scheduled_at.")
    if payload.output_id is not None and not (changes_proposal or changes_schedule):
        raise HttpError(422, "Send proposed_publish_at or scheduled_at with output_id.")
    if payload.reschedule_all and (not changes_schedule or payload.output_id is not None):
        raise HttpError(422, "Send scheduled_at without output_id when using reschedule_all.")
    if not post.is_editable and not (proposal_only or schedule_only):
        raise HttpError(409, f"Post is not editable in status {post.status}.")

    # ---- Validate-everything-first.
    #
    # Codex review found two bugs in the previous implementation:
    #   (a) ``scheduled_children.update(scheduled_at=...)`` ran BEFORE
    #       media validation, so a 422 from a foreign media asset still
    #       committed the new schedule timestamp to the DB.
    #   (b) ``post.media_attachments.all().delete()`` + the create loop
    #       were not wrapped in a transaction, so a mid-loop failure
    #       deleted the originals and persisted only a partial new set.
    # Fix: resolve every required reference and reject every invalid
    # input before any database mutation, then perform all mutations
    # inside a single ``transaction.atomic()`` block. Either everything
    # commits or nothing does.
    from django.db import transaction

    from apps.composer.models import PostMedia
    from apps.media_library.models import MediaAsset

    wanted_media: list = []
    resolved_assets: dict = {}
    if payload.media_asset_ids is not None:
        wanted_media = list(payload.media_asset_ids)
        resolved_assets = {a.id: a for a in MediaAsset.objects.filter(id__in=wanted_media, workspace=post.workspace)}
        missing = [i for i in wanted_media if i not in resolved_assets]
        if missing:
            raise HttpError(422, f"Media asset(s) not in workspace: {missing}")
        # A scheduled post may be edited, but not into one it can't publish:
        # swapping a TikTok post's video for an image, or emptying a pin's
        # media, would leave it queued to fail after the schedule route had
        # checked it.
        reason = media_change_blocker(
            post, media_types_after=usable_media_types(resolved_assets[mid] for mid in wanted_media)
        )
        if reason:
            raise HttpError(422, reason)

    from apps.approvals.edits import return_edited_to_review, review_return_notice, reviewed_content

    with transaction.atomic():
        if proposal_only or schedule_only:
            lock_copies([post.pk])
            before = None
        else:
            before = reviewed_content(post)
        if changes_schedule or changes_proposal:
            post = _get_workspace_post(request, post_id, for_write=True)
            outputs = list(post.platform_posts.all())
            if payload.output_id is not None:
                outputs = [output for output in outputs if output.pk == payload.output_id]
                if not outputs:
                    raise HttpError(404, "Output not found.")
        if changes_schedule:
            scheduled = [output for output in outputs if output.status == PlatformPost.Status.SCHEDULED]
            if not scheduled and (payload.output_id is not None or payload.reschedule_all):
                raise HttpError(409, "No selected output is scheduled.")
            if len(scheduled) > 1 and not payload.reschedule_all:
                raise HttpError(422, "Choose one scheduled output or send reschedule_all to re-time all of them.")
            if scheduled:
                _require_schedule(request)
            _require_date_change(request, post, output=bool(scheduled))
            changed = [output for output in scheduled if output.scheduled_at != date_target]
            if changed:
                _validate_output_date_target(post, changed, date_target)
                change_output_dates(changed, date_target)
        if changes_proposal:
            _require_date_change(request, post, output=True)
            if len(outputs) != 1:
                raise HttpError(422, "Choose one output for this proposed publication date.")
            output = outputs[0]
            if not output.is_reschedulable or output.scheduled_at or output.status == PlatformPost.Status.SCHEDULED:
                raise HttpError(409, "This output cannot change its proposed date in its current state.")
            if output.proposed_publish_at != date_target:
                _validate_output_date_target(post, [output], date_target)
                output.proposed_publish_at = date_target
                output.save(update_fields=["proposed_publish_at", "updated_at"])
        old_title = post.title
        update_fields: list[str] = []
        if payload.caption is not None:
            post.caption = payload.caption
            update_fields.append("caption")
        if payload.title is not None:
            post.title = payload.title
            update_fields.append("title")
        if payload.first_comment is not None:
            post.first_comment = payload.first_comment
            update_fields.append("first_comment")
        if payload.internal_notes is not None:
            post.internal_notes = payload.internal_notes
            update_fields.append("internal_notes")
        if changes_proposal:
            update_fields.append("updated_at")
        if payload.media_asset_ids is not None:
            # Replace the attachment set in order. Validated above, so
            # the only remaining failure modes are DB-level — the atomic
            # block rolls back the whole route if any single
            # ``PostMedia.objects.create`` raises.
            post.media_attachments.all().delete()
            for position, mid in enumerate(wanted_media):
                PostMedia.objects.create(
                    post=post,
                    media_asset=resolved_assets[mid],
                    position=position,
                )

        if update_fields:
            post.save(update_fields=set(update_fields) | {"updated_at"})

        # P-025: a copy carrying an approval whose text or media changed goes back to review where the mode
        # requires it; a planned one leaves the plan (P1-B37).
        returned = return_edited_to_review(post, before)
        record_title_change(post, old_title, None if request.user.is_anonymous else request.user)
        if not proposal_only:
            sync_post_scheduled_at(post)

    post.refresh_from_db()
    log_audit_entry(request, action="post.update", target_id=post.id, status_code=200)
    response = _post_to_response(request, post)
    response.review_notice = review_return_notice(returned, "content")
    return response


@router.post("/{post_id}/schedule", response=PostResponse, summary="Schedule a draft or approved post")
def schedule(request, post_id: uuid.UUID, payload: ScheduleRequest):
    enforce_http_rate_limits(request, is_write=True)
    # Same ``publish_directly`` contract as the create-with-schedule
    # branch: only keys that can publish-directly may push a post into
    # the SCHEDULED state. See ``create``.
    _require_perm(request, "create_posts")
    _require_schedule(request)
    post = _get_workspace_post(request, post_id, for_write=True)
    if not post.platform_posts.exists():
        raise HttpError(422, "Add a channel before scheduling content.")

    # Schedule every child still waiting for a plan — drafts and approved
    # copies, as the composer and the board do (P1-B32; the approval workflow
    # is checked per copy in ``transition_platform_post``). A single-account
    # key produces one child, but defensively we apply the transition to all
    # of them so we don't half-schedule.
    # Wrap the per-child transitions in a single outer atomic so a
    # mid-loop ValueError rolls back any earlier ``scheduled`` commits.
    # Without this, child 1 could be persisted as ``scheduled`` while
    # child 2's ``transition_to`` rejects the move (concurrent admin
    # edit, state-machine conflict) — the route 422s but the post is
    # left in a half-scheduled state.
    from django.db import transaction

    with transaction.atomic():
        lock_copies([post.pk])
        post = _get_workspace_post(request, post_id, for_write=True)
        drafts = copies_to_schedule(post)
        if not drafts:
            raise HttpError(409, "No draft or approved platform posts to schedule.")
        membership = effective_workspace_membership(request.user, post.workspace)
        try:
            for pp in drafts:
                require_output_date_change(membership, pp, payload.scheduled_at)
                check_platform_quota(pp.social_account)
        except PermissionDenied as exc:
            raise HttpError(403, str(exc)) from exc
        for pp in drafts:
            try:
                transition_platform_post(
                    pp,
                    "scheduled",
                    scheduled_at=payload.scheduled_at,
                    membership=getattr(request, "workspace_membership", None),
                )
            except ValueError as exc:
                raise HttpError(422, str(exc)) from exc

    post.refresh_from_db()
    log_audit_entry(request, action="post.schedule", target_id=post.id, status_code=200)
    return _post_to_response(request, post)


@router.post("/{post_id}/cancel", response=PostResponse, summary="Cancel a scheduled post (back to draft)")
def cancel(request, post_id: uuid.UUID):
    enforce_http_rate_limits(request, is_write=True)
    _require_perm(request, "create_posts")
    post = _get_workspace_post(request, post_id, for_write=True)

    scheduled_children = list(post.platform_posts.filter(status="scheduled"))
    if not scheduled_children:
        raise HttpError(409, "No scheduled platform posts to cancel.")
    from apps.members.permissions import UNSCHEDULE_REFUSAL, can_unschedule

    # Taking content out of the plan is planning (P1-B36): the same rule as the calendar and composer.
    if not can_unschedule(request.workspace_membership, post):
        raise HttpError(403, UNSCHEDULE_REFUSAL)

    # Same atomic-loop reasoning as ``schedule``: any per-child transition
    # failure rolls back the whole cancellation. Half-cancelled posts
    # would otherwise leave the publisher with a mix of ``draft`` and
    # ``scheduled`` children, which is exactly the inconsistent state
    # the route was supposed to prevent.
    from django.db import transaction

    with transaction.atomic():
        for pp in scheduled_children:
            try:
                transition_platform_post(pp, "draft")
            except ValueError as exc:
                raise HttpError(422, str(exc)) from exc

    post.refresh_from_db()
    log_audit_entry(request, action="post.cancel", target_id=post.id, status_code=200)
    return _post_to_response(request, post)
