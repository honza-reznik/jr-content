import json
import re
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.dateformat import format as date_format
from django.utils.dateparse import parse_datetime
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.approvals import comments as comment_services
from apps.approvals.edits import review_return_hint, review_return_notice
from apps.approvals.models import ApprovalAction, PostComment
from apps.calendar.drag import change_output_date, date_revision, drop_refusal, is_clearable_date_proposal
from apps.composer.managers import is_pending_content, pending_content, visible_content, with_content_item_counts
from apps.composer.models import PlatformPost, Post
from apps.credentials.models import PlatformCredential
from apps.jrc_texts import services as text_services
from apps.jrc_texts.editor_colors import HIGHLIGHT_COLORS, TEXT_COLORS
from apps.jrc_texts.models import (
    TextDocument,
    TextVersion,
    TextVersionEvent,
    TextVersionNameChange,
    WorkspaceTextColors,
)
from apps.jrc_texts.services import ConflictError
from apps.jrc_video.downloads import can_download_final, missing_for_publication
from apps.members.access import accessible_workspaces, effective_memberships, effective_workspace_membership
from apps.members.models import WorkspaceMembership
from apps.members.permissions import (
    can_comment,
    can_moderate_comments,
    can_move_to_trash,
    can_publish_directly,
    can_schedule,
    can_view_trash,
)
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

from . import new_content as new_content_drafts
from . import shotlist as shotlist_services
from .approval import approval_context, is_waiting_for, output_marks
from .board_presets import BOARD_QUERY_KEY, board_preferences, board_stage_choices
from .detail_navigation import (
    OUTPUT_TABS,
    channel_enabled,
    detail_return_to,
    enabled_outputs,
    ordered_outputs,
    output_tabs,
    selected_output,
    tab_query,
)
from .forms import PublicationDateForm
from .models import (
    ContentCategoryChange,
    ContentRename,
    ManualPublication,
    PipelineStage,
    ProductionStage,
    ShotlistChange,
)
from .output_dates import card_date, content_output_dates, output_date
from .services import (
    add_content_channel,
    addable_outputs,
    approve_all_outputs,
    can_create_content,
    can_manage_channels,
    can_rename_content,
    create_content,
    decide_output,
    initial_stages,
    latest_phase_tab,
    mark_published_manually,
    output_options,
    parse_output_choice,
    pipeline_stage,
    posting_slot_blocker,
    publication_blocker,
    remove_content_channel,
    rename_content,
    rename_output,
    require_created,
    set_publication_date,
)
from .trash import can_trash_content
from .trash_views import content_trash_count, trash_message, trash_ticket

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _memberships(user):
    """The memberships of every active client the user may work in (P2-B30: also as organization owner/admin)."""
    found = effective_memberships(user, accessible_workspaces(user).values_list("pk", flat=True))
    return sorted(found.values(), key=lambda membership: (membership.workspace.name, str(membership.workspace_id)))


def current_membership(request):
    """The membership in the current workspace, the client the menu shows (P2-B13).

    One workspace = one client: the board and the New content window and page read and write
    only here. ``RBACMiddleware`` resolves it (the workspace of the address, else the last
    one opened, else the earliest joined, the rule MCP uses too); None when the user works in no client.
    """
    membership = getattr(request, "workspace_membership", None)
    if membership is None or membership.workspace.is_archived:
        return None
    return membership


def open_workspace(request, workspace_id):
    """Make ``workspace_id`` current, as choosing it in the menu does (P2-B13).

    Global pages (the board, New content) accept ``?client=<workspace>`` from older links and from
    links that name the client they belong to. A workspace the user is not a member of is
    reported as missing. The choice is stored by ``RBACMiddleware`` once the page was shown.
    """
    if not _UUID_RE.match(str(workspace_id)):
        raise Http404
    current = current_membership(request)
    if current is not None and str(current.workspace_id) == str(workspace_id):
        return current
    membership = effective_workspace_membership(request.user, workspace_id)
    if membership is None or membership.workspace.is_archived:
        raise Http404
    request.workspace = membership.workspace
    request.workspace_membership = membership
    request.org = membership.workspace.organization
    request.org_membership = next(
        (m for m in getattr(request, "organization_memberships", []) if m.organization_id == request.org.id), None
    )
    request.navigated_workspace_membership = membership
    return membership


def _refuse_other_workspace(request, membership):
    """Writes go to the current workspace only (P2-B13, AK2); return the refusal or None.

    The form names the workspace it was shown for. If the menu switched to another client in the
    meantime (another tab), nothing is created rather than content landing at the wrong client.
    """
    current = current_membership(request)
    if current is not None and current.workspace_id == membership.workspace_id:
        return None
    name = current.workspace.name if current else "no client"
    return (
        f"This form was opened for {membership.workspace.name}, but the current client is now {name}. "
        "Nothing was saved. Reload the page to continue."
    )


def _refusal_response(request, refused, reload_url):
    """409 for a refused write, for fetch calls (plain text) and ordinary form posts (a page with the notice)."""
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return HttpResponse(refused, status=409, content_type="text/plain; charset=utf-8")
    return render(request, "jrc_production/refused.html", {"message": refused, "reload_url": reload_url}, status=409)


def _board_url(request):
    """The board of the page's client, with the last view and filters used there.

    The page's workspace may differ from the board shown last (a notification opened another
    client's content): the link then returns to that client's board, without the old filter.
    """
    board = reverse("jrc_production:board")
    current = current_membership(request)
    if current is None:
        return board
    params = {"client": str(current.workspace_id)}
    last = QueryDict(request.session.get(BOARD_QUERY_KEY, ""))
    if last.get("client") == params["client"]:
        params.update(last.items())
        params["resume"] = "1"
    return f"{board}?{urlencode(params)}"


def _visible_comment_counts(posts, user):
    """Count comments the viewer may read (clients see external threads only)."""
    by_workspace = {}
    for post in posts:
        by_workspace.setdefault(post.workspace_id, []).append(post)
    counts = {}
    for group in by_workspace.values():
        labels = {post.pk: set() for post in group}
        pending = list(comment_services.get_visible_comments(group, user, group[0].workspace))
        while pending:
            comment = pending.pop()
            counts[comment.post_id] = counts.get(comment.post_id, 0) + 1
            if comment.version_label:
                labels[comment.post_id].add(comment.version_label)
            pending.extend(comment.visible_replies)
        for post in group:
            post.comment_version_labels = sorted(labels[post.pk])
    return counts


def _board_card(post, membership, comment_count=0):
    from .board_actions import can_approve_now, stage_moves
    from .services import may_decide_output, script_drop_refusal

    stage = pipeline_stage(post)
    variants = post.platform_posts.all()
    dates = card_date(post)
    # P2-B25: one rule for the stages a card offers and the detail's Stage field.
    moves = stage_moves(post, membership)
    can_approve = can_approve_now(post, membership, moves)
    waiting = [pp for pp in variants if pp.status in {"pending_review", "pending_client"}]
    has_plan = any(pp.publication_timing.at or pp.status == "scheduled" for pp in variants)
    can_drop_script = has_plan and not script_drop_refusal(post, membership)
    can_drop_ready = bool(waiting) and all(may_decide_output(pp, membership, approving=True) for pp in waiting)
    can_drop_published = can_publish_directly(membership) and any(
        pp.status in {"draft", "approved", "scheduled"} for pp in variants
    )
    can_trash = can_trash_content(membership, post, list(variants)) and not any(
        pp.status == "publishing" for pp in variants
    )
    return {
        "post": post,
        "stage": stage,
        "moves": [(value, PipelineStage(value).label) for value in moves],
        # P2-B23: the stages a drag or the card menu offers; a drag elsewhere is explained by the server.
        "move_values": " ".join(str(value) for value in moves),
        # Selected with Shift / Cmd / Ctrl (or a held finger) for the action bar.
        "selectable": bool(
            moves or can_approve or can_trash or can_drop_script or can_drop_ready or can_drop_published
        ),
        "waiting_for_approval": bool(waiting),
        "can_drop_script": can_drop_script,
        "can_drop_ready": can_drop_ready,
        "can_drop_published": can_drop_published,
        "can_approve": can_approve,
        "can_trash": can_trash,
        # Ready needs a date; offered from Approved, and from a draft where approval is not required (P1-B27).
        "can_plan": PipelineStage.READY in moves,
        "client_review": any(pp.status == "pending_client" for pp in variants),
        # The nearest upcoming format date and the count of other dated formats.
        "date": dates.at,
        "date_label": dates.label,
        "date_more": dates.more,
        "output_dates": dates.dated_outputs,
        "upcoming_date": dates.upcoming_at,
        "comment_count": comment_count,
        "content_item_count": sum(v.content_item_count for v in variants),
        "channels": _card_channels(dates.formats),
    }


def _card_channels(dates):
    """The board shows the content as a whole (P2-B14): each channel once, with its outputs' formats."""
    channels = {}
    for date in dates:
        variant = date.output
        account = variant.social_account
        entry = channels.setdefault(
            account.pk,
            {
                "account": account,
                "name": account.jrc_channel_name or account.jrc_platform_name,
                "formats": [],
                "dates": [],
            },
        )
        name = variant.display_name
        entry["formats"].append(name)
        entry["dates"].append({"name": name, "date": date})
    return list(channels.values())


def _sort_cards(cards, *, newest_first=False):
    """Order of a board column (P2-B03).

    Dated cards come first, the nearest date at the top; below them the undated ones in the order they
    were created, so the newest content is at the very bottom. Published (``newest_first``) keeps its
    order: the latest publication at the top, undated cards after them by their latest change.
    """
    if newest_first:
        cards.sort(key=lambda card: card["post"].updated_at, reverse=True)
        dated = [card for card in cards if card["date"]]
        dated.sort(key=lambda card: card["date"], reverse=True)
        return dated + [card for card in cards if not card["date"]]
    cards.sort(key=lambda card: (card["post"].created_at, str(card["post"].pk)))

    def sort_date(card):
        return card.get("upcoming_date") if card.get("stage") == PipelineStage.READY else card["date"]

    dated = [card for card in cards if sort_date(card)]
    dated.sort(key=sort_date)
    return dated + [card for card in cards if not sort_date(card)]


def _board_context(request):
    """The board of the current workspace (P2-B13): one client, no client filter."""
    client = request.GET.get("client", "")
    membership = open_workspace(request, client) if client else current_membership(request)
    if membership is not None and not request.headers.get("HX-Request"):
        request.navigated_workspace_membership = membership
    selected = str(membership.workspace_id) if membership else ""
    stage_choices = board_stage_choices(membership.workspace if membership else None)
    preferences = board_preferences(request, membership, stage_choices)
    form = preferences["board_filter_form"]
    filters = form.cleaned_data
    channel = filters["channel"]
    query = filters["q"]
    params = preferences["board_query_params"]
    board_query = urlencode(params)
    if request.session.get(BOARD_QUERY_KEY) != board_query:
        request.session[BOARD_QUERY_KEY] = board_query
    posts = Post.objects.filter(workspace_id=selected or None).exclude(pending_content())
    if channel == "none":
        posts = posts.exclude(pk__in=PlatformPost.objects.values("post_id"))
    elif channel:
        # A subquery, not a join: one channel may carry several outputs of a content (P2-B14).
        posts = posts.filter(pk__in=PlatformPost.objects.filter(social_account_id=channel).values("post_id"))
    if filters["category"]:
        posts = posts.filter(category_id=filters["category"])
    if filters["author"]:
        posts = posts.filter(author_id=filters["author"])
    if filters["only_mine"]:
        posts = posts.filter(author=request.user)
    posts = list(
        # P1-B09: shotlist progress on the card ("3/7 done").
        shotlist_services.with_shotlist_progress(
            posts.select_related("workspace", "author", "category", "jrc_production")
        )
        .prefetch_related(
            Prefetch(
                "platform_posts",
                queryset=with_content_item_counts(
                    PlatformPost.objects.select_related(
                        "social_account__jrc_channel", "jrc_publication", "manual_schedule_recorded_by"
                    )
                ),
            ),
            Prefetch("jrc_thumbnails", queryset=_thumbnail_previews(), to_attr="thumbnail_previews"),
        )
        .order_by("-updated_at", "id")
    )
    stage = filters["stage"]
    available = dict(stage_choices)
    # Existing approvals can outlive a workflow change. Keep those cards actionable in Editing.
    column_for_stage = {value: value if value in available else PipelineStage.EDITING for value in PipelineStage.values}
    if stage:
        posts = [post for post in posts if column_for_stage[pipeline_stage(post)] == stage]
    start, end = filters["date_from"], filters["date_to"]
    if posts and (start or end):
        zone = ZoneInfo(membership.workspace.effective_timezone)

        def in_range(post):
            days = (timezone.localdate(row.at, zone) for row in content_output_dates(post) if row.at)
            return any((not start or start <= day) and (not end or day <= end) for day in days)

        posts = [post for post in posts if in_range(post)]
    search_warning = ""
    if query:
        from .search import search_content

        posts, search_warning = search_content(posts, request.user, query)
    comment_counts = _visible_comment_counts(posts, request.user)
    # P2-B23 (JRC-66): "+" in a column opens New content in that stage, only where this role may start content.
    startable = set(initial_stages(membership)) if membership else set()
    columns = {
        value: {"value": value, "label": label, "cards": [], "can_add": value in startable}
        for value, label in stage_choices
    }
    waiting = []
    for post in posts:
        if is_waiting_for(post, membership):
            waiting.append(post)
        card = _board_card(post, membership, comment_counts.get(post.pk, 0))
        columns[column_for_stage[card["stage"]]]["cards"].append(card)
    for column in columns.values():
        column["cards"] = _sort_cards(column["cards"], newest_first=column["value"] == PipelineStage.PUBLISHED)
    return {
        **preferences,
        "columns": list(columns.values()),
        "stage_choices": stage_choices,
        "waiting_for_you": waiting,
        "workspace": membership.workspace if membership else None,
        "can_create": bool(membership and can_create_content(membership)),
        "can_view_trash": can_view_trash(membership),
        # The board's own workspace; the move form sends it back so the board reopens on it.
        "selected_client": selected,
        "selected_channel": channel,
        "channels": form.channels,
        "selected_stage": stage,
        "total": len(posts),
        "search_query": query,
        "quick_query": filters["title"] or query,
        "clear_search_url": "?" + urlencode({**params, "q": "", "title": ""}),
        "search_warning": search_warning,
        "board_session_query": board_query,
    }


@login_required
@require_GET
def board(request):
    try:
        context = _board_context(request)
    except ValidationError as exc:
        return HttpResponseBadRequest(" ".join(exc.messages), content_type="text/plain; charset=utf-8")
    return render(request, "jrc_production/board.html", context)


def creation_options(membership):
    """What may be created in the current workspace (P2-B03, P2-B13, P2-B23): the New content window and page.

    ``membership`` is the one in the current workspace (``current_membership``). New content always
    goes there, so there is never a client to choose: ``fixed`` is that client with its enabled
    channels and the stages new content may start in (``initial_stages``), or None when the user
    may not create content in it. ``clients`` keeps the list form the templates test.
    """
    if membership is None or not can_create_content(membership):
        return {"clients": [], "fixed": None}
    channels = list(
        SocialAccount.objects.filter(workspace_id=membership.workspace_id, jrc_channel__is_enabled=True)
        .select_related("jrc_channel")
        .order_by("account_name", "id")
    )
    # P2-B26/P2-B23: the formats each channel offers (its settings), the same list as the detail's output tags;
    # ``outputs`` flat for the New content page, ``output_groups`` per channel for the window (JRC-50).
    outputs = output_options(membership.workspace)
    entry = {
        "workspace": membership.workspace,
        "channels": channels,
        "outputs": outputs,
        "output_groups": [
            {"account": account, "formats": [o for o in outputs if o["account"].pk == account.pk]}
            for account in channels
        ],
        "stages": [(value, PipelineStage(value).label) for value in initial_stages(membership)],
        # Clients start content with a concept only; the script and the shotlist are team work.
        "can_write_texts": bool(membership.effective_permissions.get("create_posts", False)),
        "can_plan": PipelineStage.READY in initial_stages(membership),
    }
    return {"clients": [entry], "fixed": entry}


def _slot_publish_at(date, time):
    """``datetime-local`` value for a calendar slot's date and time, or "" when either is not valid.

    Calendars send ``YYYY-MM-DD`` and a 24-hour time; the hour may come with or without a leading
    zero (``8:00`` or ``08:00``, as the composer accepted). The value is always normalized.
    """
    try:
        day = datetime.strptime(date, "%Y-%m-%d").date()
        moment = datetime.strptime(time, "%H:%M").time()
    except ValueError:
        return ""
    return f"{day:%Y-%m-%d}T{moment:%H:%M}"


def _publish_at(workspace, value):
    """The submitted ``datetime-local`` value in the client's time zone, or None when empty."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValidationError("Choose a valid publication date and time.") from None
    return timezone.make_aware(parsed, ZoneInfo(workspace.effective_timezone or "UTC"))


def _safe_next(request):
    target = request.POST.get("next", "")
    if (
        target.startswith("/")
        and not target.startswith("//")
        and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=False)
    ):
        return target
    return ""


def created_message(post, detail_url):
    """The notice after any content is created, with a link to it (P2-B03, point 5a)."""
    stage = PipelineStage(pipeline_stage(post)).label
    return format_html(
        '“{}” was added to {}. <a href="{}" class="font-semibold underline">Open it</a>',
        post.title,
        stage,
        detail_url,
    )


def _new_content_page(request, *, values=None, error="", status=200):
    from apps.composer.output_formats import channel_default

    options = creation_options(current_membership(request))
    if not options["clients"]:
        raise PermissionDenied("You cannot create content.")
    values = values or {}
    chosen = values.get("channels") or []
    accounts = {str(account.pk): account for account in options["fixed"]["channels"]}
    chosen_outputs = []
    for value in chosen:
        account_id, output_format = parse_output_choice(value)
        if not output_format and account_id in accounts:
            output_format = channel_default(accounts[account_id])
        chosen_outputs.append(f"{account_id}:{output_format}")
    return render(
        request,
        "jrc_production/content_new_resumable.html",
        {
            **options,
            "values": values,
            "chosen_channels": chosen_outputs,
            "resumable_drafts": new_content_drafts.resumable(request.user, options["fixed"]["workspace"]),
            "error": error,
            "board_url": _board_url(request),
            # P2-B51 (JRC-66): greyed sections; opening one creates the content (``create``, ``open_tab``).
            "tabs": TABS,
        },
        status=status,
    )


@login_required
@require_GET
def new_content(request):
    """An empty content detail to fill in (P2-B03, point 1b); the old composer's "new post" lands here."""
    date, time = request.GET.get("date", ""), request.GET.get("time", "") or "09:00"
    publish_at = _slot_publish_at(date, time) if date else ""
    stage = request.GET.get("stage", "")
    account = request.GET.get("account", "")
    values = {
        "publish_at": publish_at,
        "stage": stage if stage in PipelineStage.values else "",
        "channels": [account] if _UUID_RE.match(account) else [],
    }
    if request.GET.get("client"):
        # Links from a client's calendar name it; the page then opens in that client (P2-B13).
        open_workspace(request, request.GET["client"])
    return _new_content_page(request, values=values)


def _card_for(post, membership):
    """A board card of just created content, as the board renders it (P2-B23: the window adds it in place)."""
    post = (
        shotlist_services.with_shotlist_progress(
            Post.objects.select_related("workspace", "author", "category", "jrc_production")
        )
        .prefetch_related(
            Prefetch(
                "platform_posts",
                queryset=with_content_item_counts(
                    PlatformPost.objects.select_related(
                        "social_account__jrc_channel", "jrc_publication", "manual_schedule_recorded_by"
                    )
                ),
            )
        )
        .get(pk=post.pk)
    )
    post.comment_version_labels = []
    return post, _board_card(post, membership)


@login_required
@require_POST
def create(request):
    """Create content from the New content window or the New content page (P2-B03, P2-B23)."""
    # Resolve against the current user's memberships before parsing a submitted UUID.
    memberships = {str(m.workspace_id): m for m in _memberships(request.user)}
    membership = memberships.get(request.POST.get("workspace", ""))
    if membership is None:
        raise Http404
    workspace = membership.workspace
    from_page = request.POST.get("origin") == "page"
    in_place = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    refused = _refuse_other_workspace(request, membership)
    if refused:
        return _refusal_response(
            request, refused, reverse("jrc_production:new_content") if from_page else reverse("jrc_production:board")
        )
    values = {
        "title": request.POST.get("title", ""),
        "description": request.POST.get("description", ""),
        "script": request.POST.get("script", ""),
        "shotlist": request.POST.get("shotlist", ""),
        "stage": request.POST.get("stage", "") or ProductionStage.IDEA,
        "publish_at": request.POST.get("publish_at", ""),
        # The window sends outputs (channel:format); the New content page channels (default format).
        "channels": request.POST.getlist("outputs") + request.POST.getlist("channels"),
    }
    open_tab = request.POST.get("open_tab", "")
    pending = from_page and open_tab in TABS
    try:
        post = create_content(
            workspace,
            values["title"] if values["title"].strip() or not pending else "Untitled content",
            request.user,
            social_account_ids=values["channels"],
            description=values["description"],
            stage=values["stage"],
            publish_at=_publish_at(workspace, values["publish_at"]),
            script=values["script"],
            shotlist=values["shotlist"].splitlines(),
            pending=pending,
        )
    except ValidationError as exc:
        error = " ".join(exc.messages)
        if from_page:
            return _new_content_page(request, values=values, error=error, status=400)
        if in_place:
            return HttpResponseBadRequest(error, content_type="text/plain; charset=utf-8")
        messages.error(request, error)
        return redirect(_safe_next(request) or reverse("jrc_production:board") + f"?client={workspace.id}")
    detail_url = reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.id, "post_id": post.id})
    if pending:
        return redirect(detail_url + tab_query(open_tab) + f"#content-tab-{open_tab}")
    if from_page:
        # The page opens the new content itself; the notice says where it went.
        messages.success(request, f"Content created in {PipelineStage(pipeline_stage(post)).label}.")
        return redirect(detail_url + "?" + urlencode({"return": _board_url(request)}))
    if in_place:
        # P2-B23 (JRC-51): the window stays on the page it was opened from; the page announces the
        # content itself ("New content created: <title>") and the board adds its card in place.
        post, card = _card_for(post, membership)
        html = render_to_string(
            "jrc_production/_board_card.html", {"card": card, "selected_client": str(workspace.id)}, request=request
        )
        return JsonResponse(
            {
                "url": detail_url,
                "title": post.title,
                "stage": card["stage"],
                "card": html,
                "accounts": sorted({str(copy.social_account_id) for copy in post.platform_posts.all()}),
            },
            status=201,
        )
    messages.success(request, created_message(post, detail_url))
    return redirect(_safe_next(request) or reverse("jrc_production:board") + f"?client={workspace.id}")


@login_required
@require_POST
def move(request, workspace_id, post_id):
    workspace = get_object_or_404(Workspace, pk=workspace_id, is_archived=False)
    post = get_object_or_404(Post, pk=post_id, workspace=workspace)
    require_created(post)
    try:
        scheduled_at = None
        if request.POST.get("scheduled_at"):
            try:
                scheduled_at = parse_datetime(request.POST["scheduled_at"])
            except ValueError:
                scheduled_at = None
            if scheduled_at is not None and timezone.is_naive(scheduled_at):
                scheduled_at = timezone.make_aware(scheduled_at, ZoneInfo(workspace.effective_timezone))
        from .board_actions import board_move

        moved, notice = board_move(
            post,
            request.POST.get("stage", ""),
            request.user,
            expected_stage=request.POST.get("expected_stage", ""),
            scheduled_at=scheduled_at,
            comment=request.POST.get("comment", ""),
        )
    except (ValidationError, ValueError) as exc:
        error = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        messages.error(request, error)
    else:
        messages.success(request, notice)
    return redirect(_board_url(request))


@login_required
@require_POST
def rename(request, workspace_id, post_id):
    """Rename content from its detail page. The one rule is ``services.rename_content``."""
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    if effective_workspace_membership(request.user, workspace) is None:
        raise Http404
    post = get_object_or_404(Post, pk=post_id, workspace=workspace)
    ajax = request.headers.get("Accept") == "application/json"
    try:
        reverted = rename_content(post, request.POST.get("title", ""), request.user)
    except ValidationError as exc:
        error = " ".join(exc.messages)
        if ajax:
            return JsonResponse({"error": error}, status=400)
        messages.error(request, error)
    else:
        notice = "The title is unchanged." if reverted is None else "Content renamed."
        if reverted:
            notice += " " + review_return_notice(reverted, "title")
        if ajax:
            post.refresh_from_db(fields=["title"])
            return JsonResponse({"title": post.title, "message": notice})
        messages.success(request, notice)
    return redirect(reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.pk, "post_id": post.pk}))


# P1-B08: Concept (the idea worked out in versions) comes before the Script.
TABS = (
    "concept",
    "script",
    "shotlist",
    "content",
    "thumbnails",
    "caption",
    "approval",
    "discussion",
    "publish",
    "history",
)


def _enabled_caption_accounts(post):
    """Only explicitly attached channels; switched-off copies keep their stored work.

    Reading or saving a caption must never attach another client channel implicitly.
    """
    accounts = SocialAccount.objects.filter(
        workspace_id=post.workspace_id, platform_posts__post=post, platform_posts__trashed_at__isnull=True
    ).select_related("jrc_channel")
    return [account for account in accounts.order_by("account_name") if channel_enabled(account)]


def _thumbnail_previews():
    from apps.jrc_thumbnails.models import ChannelThumbnail

    return ChannelThumbnail.objects.select_related("platform_post__social_account__jrc_channel")


def _caption_channels(post, submitted=None, *, include_trashed=False):
    documents = {
        document.platform_post_id: document
        for document in TextDocument.objects.filter(post=post, kind=TextDocument.Kind.CAPTION).prefetch_related(
            Prefetch(
                "versions",
                queryset=TextVersion.objects.filter(state="final")
                .select_related("created_by", "label")
                .order_by("-number"),
                to_attr="saved_versions",
            )
        )
    }
    channels = []
    for variant in ordered_outputs(post, include_trashed=include_trashed):
        account = variant.social_account
        key = str(variant.pk)
        if variant.trashed_at is not None:
            channels.append({"variant": variant, "label": variant.output_title + " (in Trash)"})
            continue
        document = documents.get(variant.pk)
        versions = document.saved_versions if document else []
        latest = versions[0] if versions else None
        saved_text = latest.text if latest else variant.effective_caption
        enabled = channel_enabled(account)
        if not enabled and not (latest or (variant.platform_specific_caption or "").strip()):
            continue
        submitted_caption = (submitted or {}).get("caption") if (submitted or {}).get("platform_post") == key else None
        current_text = submitted_caption if submitted_caption is not None else saved_text
        channels.append(
            {
                "key": key,
                "variant": variant,
                "account": account,
                "enabled": enabled,
                "platform_label": account.get_platform_display(),
                "label": variant.output_title,
                "document": document,
                "latest": latest,
                "text": current_text,
                "char_count": account.caption_wire_length(current_text),
                "char_limit": account.char_limit,
                "escaped_chars": account.escaped_chars,
                "versions": versions,
                "reopens_review": review_return_hint(variant),
            }
        )
    return channels


def _create_missing_copy(post, account_id):
    """Legacy caption/video forms may reference a copy, but never attach a new channel implicitly.

    ``new:<account>`` keys predate outputs (P2-B14); they resolve to the channel's first output.
    """
    variant = min(
        post.platform_posts.filter(social_account_id=account_id),
        key=lambda item: item.output_sort_key,
        default=None,
    )
    if variant is None:
        raise ValidationError("Add this channel to the content first.")
    return variant


@login_required
@require_http_methods(["GET", "POST"])
def content_detail(request, workspace_id, post_id):
    """Show a workspace member the shared content page and its audit history."""
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    membership = effective_workspace_membership(request.user, workspace)
    if membership is None:
        raise Http404

    post = get_object_or_404(
        Post.objects.filter(visible_content(request.user), workspace=workspace)
        .select_related("workspace", "author", "jrc_production__stage_changed_by")
        .prefetch_related(
            Prefetch(
                "platform_posts",
                queryset=PlatformPost.objects.select_related(
                    "social_account__jrc_channel", "jrc_publication", "manual_schedule_recorded_by"
                ),
            )
        ),
        pk=post_id,
    )
    pending = is_pending_content(post)
    if pending and request.method == "POST" and not can_create_content(membership):
        raise PermissionDenied("You cannot create content.")
    active_tab = request.GET.get("tab", "")
    if active_tab == "video":
        active_tab = "content"
    if active_tab == "comments":  # Existing links and notifications remain valid.
        active_tab = "discussion"
    if active_tab not in TABS:
        # P2-B25 (JRC-28): without a chosen tab the detail opens on the last phase reached.
        active_tab = latest_phase_tab(post)
    return_to = detail_return_to(request)
    output_key = request.GET.get("output", "")

    external_comment_audience = membership.workspace_role in (
        WorkspaceMembership.WorkspaceRole.CLIENT,
        WorkspaceMembership.WorkspaceRole.VIEWER,
    )
    can_edit_captions = text_services.can_edit_text(post, membership)
    caption_error = ""
    channel_error = ""
    date_form = None
    date_target = ""
    date_error = ""
    action = request.POST.get("action")
    date_actions = {
        "set_date",
        "change_proposed_output_date",
        "change_output_date",
        "propose_output_date",
        "clear_output_date",
    }
    if request.method == "POST" and action == "change_pending_stage":
        try:
            new_content_drafts.change_stage(request, workspace_id, post_id)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect(request.path + tab_query(active_tab, output=output_key, return_to=return_to))
    if request.method == "POST" and action in date_actions:
        require_created(post)
        if action == "set_date" and not can_schedule(membership):
            raise PermissionDenied("You cannot schedule content.")
        # P2-B48 (AK1): a date tag in the header changes one output's date and returns to the open tab.
        from_header = request.POST.get("from_header") == "1"
        header_return = request.get_full_path()
        if not from_header:
            active_tab = "publish"
        try:
            variant = get_object_or_404(PlatformPost, pk=request.POST.get("platform_post"), post=post)
        except ValidationError:
            raise Http404 from None
        if action != "set_date" and (refusal := drop_refusal(variant, membership, date_only=True)):
            status, message = refusal
            if status == 403:
                raise PermissionDenied(message)
        date_target = str(variant.pk)
        output_key = date_target
        date_form = PublicationDateForm(
            request.POST, auto_id=f"date-{variant.pk}-%s", require_future=action == "set_date"
        )
        clearing = action == "clear_output_date"
        if clearing:
            valid = True
        else:
            with timezone.override(ZoneInfo(workspace.effective_timezone)):
                valid = date_form.is_valid()
        if valid:
            try:
                value = None if clearing else date_form.cleaned_data["scheduled_at"]
                if action == "set_date":
                    set_publication_date(
                        post,
                        variant.pk,
                        request.user,
                        value,
                        revision=request.POST.get("date_revision"),
                        confirm_manual=True,
                    )
                else:
                    change_output_date(
                        variant,
                        membership,
                        value,
                        proposal_only=action == "change_proposed_output_date",
                        undated=action == "propose_output_date",
                        revision=request.POST.get("date_revision", "" if from_header else None),
                    )
            except ValidationError as exc:
                date_error = " ".join(exc.messages)
            else:
                if from_header and request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    updated_output = PlatformPost.objects.get(pk=variant.pk, post=post)
                    updated_date = output_date(updated_output)
                    with timezone.override(ZoneInfo(workspace.effective_timezone)):
                        local_value = (
                            timezone.localtime(updated_date.at).strftime("%Y-%m-%dT%H:%M") if updated_date.at else ""
                        )
                        date_html = render_to_string("jrc_production/_output_date_text.html", {"date": updated_date})
                    return JsonResponse(
                        {
                            "date_html": date_html,
                            "value": local_value,
                            "revision": date_revision(updated_date.output),
                            "state": updated_date.state,
                            "action": _header_date_action(updated_date),
                            "can_clear": is_clearable_date_proposal(updated_output),
                        }
                    )
                messages.success(
                    request,
                    "Manual scheduling recorded."
                    if action == "set_date"
                    else f"Publication date of {variant.output_title} updated."
                    if from_header
                    else "Publication date updated.",
                )
                if from_header:
                    return redirect(header_return)
                return redirect(request.path + tab_query("publish", output=variant.pk, return_to=return_to))
        if from_header and request.headers.get("X-Requested-With") == "XMLHttpRequest":
            error = date_error or " ".join(date_form.errors.get("scheduled_at", ["Choose a valid date and time."]))
            return JsonResponse({"error": error}, status=400)
        if from_header:
            error = date_error or " ".join(date_form.errors.get("scheduled_at", ["Choose a valid date and time."]))
            messages.error(request, f"{variant.output_title}: {error}")
            return redirect(header_return)
    elif request.method == "POST" and action == "queue_output":
        from apps.calendar.models import Queue

        active_tab = "publish"
        output_key = date_target = request.POST.get("platform_post", "")
        queue_id = request.POST.get("queue", "")
        if not _UUID_RE.fullmatch(queue_id) or not _UUID_RE.fullmatch(output_key):
            raise Http404
        queue = get_object_or_404(Queue, pk=queue_id, workspace=workspace, is_active=True)
        try:
            set_publication_date(post, output_key, request.user, queue=queue)
        except ValidationError as exc:
            date_error = " ".join(exc.messages)
        else:
            messages.success(request, "Output added to the next available posting slot.")
            return redirect(request.path + tab_query("publish", output=output_key, return_to=return_to))
    elif request.method == "POST" and request.POST.get("action") in {"add_channel", "remove_channel", "rename_output"}:
        notice = "Content channels updated."
        try:
            if request.POST["action"] == "add_channel":
                account_id, output_format = parse_output_choice(request.POST.get("channel"))
                account = get_object_or_404(SocialAccount, pk=account_id, workspace=workspace)
                add_content_channel(post, account.pk, request.user, output_format)
            elif request.POST["action"] == "rename_output":
                rename_output(post, request.POST.get("platform_post"), request.user, request.POST.get("output_name"))
                notice = "Output name saved."
            else:
                variant = get_object_or_404(PlatformPost, pk=request.POST.get("platform_post"), post=post)
                output = remove_content_channel(post, variant.pk, request.user)
                notice = trash_message("Output moved to Trash.", trash_ticket("output", post, output, membership))
        except ValidationError as exc:
            channel_error = " ".join(exc.messages)
        except PermissionDenied as exc:
            if request.POST["action"] == "remove_channel" and not can_move_to_trash(post, membership):
                raise
            # P1-B37: the deletion rule explains itself (planned content needs the planning right).
            channel_error = str(exc) or "You cannot change channels for this content."
        else:
            messages.success(request, notice)
            return redirect(
                request.path + tab_query(active_tab, output=output_key, return_to=return_to) + "#content-channels"
            )
    elif request.method == "POST":
        if request.POST.get("action") != "save_caption":
            return HttpResponseBadRequest("Unknown action.")
        if not can_edit_captions:
            raise PermissionDenied("You cannot edit captions for this content.")
        target = request.POST.get("platform_post", "")
        output_key = target
        variant = None
        if not target.startswith("new:"):
            try:
                variant = get_object_or_404(
                    PlatformPost.objects.select_related("post", "social_account"),
                    pk=target,
                    post=post,
                )
            except ValidationError:
                # Not a UUID at all: the same answer as an unknown copy, not an error page (P2-FABLE).
                raise Http404 from None
        # Textareas can submit Windows-style line endings even though the browser
        # counter treats every newline as one character. Store and count one form.
        caption = request.POST.get("caption", "").replace("\r\n", "\n").replace("\r", "\n")
        if variant is None:
            new_account = next((a for a in _enabled_caption_accounts(post) if f"new:{a.pk}" == target), None)
            if new_account is None:
                raise Http404("This channel is not enabled for this client.")
            limit_account = new_account
        else:
            limit_account = variant.social_account
        if limit_account.caption_wire_length(caption) > limit_account.char_limit:
            caption_error = f"Caption exceeds the {limit_account.char_limit}-character limit."
        else:
            try:
                with transaction.atomic():
                    get_object_or_404(Post.objects.select_for_update(), pk=post.pk)
                    if variant is None:
                        variant = _create_missing_copy(post, target.removeprefix("new:"))
                    base_id = request.POST.get("base_version", "")
                    result = text_services.save_caption(
                        post.pk, variant.pk, request.user, caption, base_version_id=base_id or None
                    )
            except ConflictError as exc:
                caption_error = str(exc) or "This caption changed in another tab. Reload the page."
            except ValidationError as exc:
                caption_error = " ".join(exc.messages)
            else:
                notice = review_return_notice(result.returned, "caption")
                messages.success(request, f"Caption saved as a new version. {notice}".strip())
                return redirect(request.path + tab_query("caption", output=variant.pk, return_to=return_to))

    caption_channels = []
    outputs = []
    if active_tab == "caption":
        caption_channels = _caption_channels(
            post, request.POST if request.method == "POST" else None, include_trashed=can_view_trash(membership)
        )
        outputs = [item["variant"] for item in caption_channels if item["variant"].trashed_at is None]
        version_key = request.GET.get("version", "")
        if not output_key and _UUID_RE.fullmatch(version_key):
            # Older comment links identify the caption by its saved version alone.
            output_key = str(
                TextVersion.objects.filter(
                    pk=version_key, document__post=post, document__kind=TextDocument.Kind.CAPTION
                )
                .values_list("document__platform_post_id", flat=True)
                .first()
                or ""
            )
    elif active_tab in ("publish", "content"):
        outputs = enabled_outputs(post)
    elif active_tab == "thumbnails":
        from apps.jrc_thumbnails.services import video_outputs

        outputs = video_outputs(post)
    unavailable_output = None
    if (
        output_key
        and active_tab in {"content", "thumbnails", "publish"}
        and _UUID_RE.fullmatch(output_key)
        and not any(str(item.pk) == output_key for item in outputs)
    ):
        unavailable_output = (
            post.platform_posts.filter(pk=output_key, social_account__workspace_id=workspace.pk)
            .select_related("social_account__jrc_channel")
            .first()
        )
    if active_tab == "content":
        if unavailable_output is None:
            from apps.jrc_video.presentation import opening_content_output

            output_key = opening_content_output(outputs, output_key, request.GET.get("item", ""))
        else:
            outputs = sorted([*outputs, unavailable_output], key=lambda item: item.output_sort_key)
    output = unavailable_output or selected_output(outputs, output_key)
    can_view_internal_notes = membership.workspace_role not in ("client", "viewer")
    visible_comments = comment_services.get_comments_for_post(post, request.user)
    comments = [c for c in visible_comments if comment_services.section_key(c)[0] == "discussion"]
    history = [
        {
            "kind": "stage",
            "created_at": change.created_at,
            "label": f"Moved from {change.get_from_stage_display()} to {change.get_to_stage_display()}",
            "actor": change.user,
            "note": change.note,
            "can_view_note": can_view_internal_notes or change.note_visibility == "external",
        }
        for change in post.jrc_stage_changes.select_related("user").all()
    ]
    approval_actions = list(
        ApprovalAction.objects.filter(post=post).select_related("user", "platform_post__social_account__jrc_channel")
    )
    history.extend(
        {
            "kind": "approval",
            "created_at": action.created_at,
            # P2-B30: "Approved by Jana on behalf of the client" when an owner/admin approved for the client.
            # P2-B49: a decision about one output names it.
            "label": (action.summary() if action.on_behalf_of_client else action.get_action_display())
            + (f" · {action.platform_post.output_title}" if action.platform_post_id else ""),
            "actor": action.user,
            "note": action.comment,
            "can_view_note": can_view_internal_notes or action.note_visibility == "external",
        }
        for action in approval_actions
    )
    history.extend(
        {
            "kind": "publication",
            "created_at": publication.published_at,
            "label": f"Marked {publication.platform_post.output_title} as published",
            "actor": publication.published_by,
            "note": publication.post_url,
            "can_view_note": True,
        }
        for publication in ManualPublication.objects.filter(platform_post__post=post).select_related(
            "published_by", "platform_post__social_account__jrc_channel"
        )
    )
    history.extend(
        {
            "kind": "rename",
            "created_at": change.created_at,
            "label": (
                f"Renamed from “{change.old_title}” to “{change.new_title}”"
                if change.old_title and change.new_title
                else f"Named “{change.new_title}”"
                if change.new_title
                else f"Title “{change.old_title}” removed"
            ),
            "actor": change.user,
            "note": "",
            "can_view_note": True,
        }
        for change in ContentRename.objects.filter(post=post).select_related("user")
    )
    history.extend(
        {
            "kind": "carousel",
            "created_at": change.created_at,
            "label": f"Reordered carousel items for {change.output_label}",
            "actor": change.user,
            "note": "New order by previous position: "
            + ", ".join(map(str, change.previous_positions))
            + (f". {change.review_notice}" if change.review_notice else "."),
            "can_view_note": True,
        }
        for change in post.jrc_carousel_order_changes.select_related("user")
    )
    history.extend(
        {
            "kind": "shotlist",
            "created_at": change.created_at,
            "label": _SHOTLIST_HISTORY_LABELS[change.action].format(text=change.item_text),
            "actor": change.user,
            "note": "",
            "can_view_note": True,
        }
        for change in post.jrc_shotlist_changes.select_related("user").all()
    )
    from apps.jrc_video.models import VideoActivity, VideoVersion

    history.extend(
        {
            "kind": "video",
            "created_at": version.uploaded_at,
            "label": (
                # P2-B15: the same file used for another output names both outputs.
                f"Used video {version.copied_from_label} for {version.video.platform_post.output_title}"
                f" as v{version.number}"
                + (" · comments kept" if version.comments_copied is not None else " · without comments")
                if version.copied_from_label
                else f"Uploaded video v{version.number} · {version.video.platform_post.output_title}"
            ),
            "actor": version.uploaded_by,
            "note": "",
            "can_view_note": True,
        }
        for version in VideoVersion.all_objects.filter(video__platform_post__post=post)
        .exclude(status=VideoVersion.Status.UPLOADING)
        .select_related("uploaded_by", "video__platform_post__social_account__jrc_channel")
    )
    history.extend(
        {
            "kind": "video",
            "created_at": event.created_at,
            "label": f"{event.get_action_display()} · v{event.version.number} · {event.version.video.platform_post.output_title}",
            "actor": event.actor,
            "note": "",
            "can_view_note": True,
        }
        for event in VideoActivity.objects.filter(version__video__platform_post__post=post).select_related(
            "actor", "version__video__platform_post__social_account__jrc_channel"
        )
    )
    history.extend(
        {
            "kind": "text",
            "created_at": version.finalized_at,
            "label": (
                f"Saved {version.document.get_kind_display()} version {version.number}"
                + (f" · {version.document.platform_post.output_title}" if version.document.platform_post_id else "")
                + (" · Empty text" if not version.text.strip() else "")
            ),
            "actor": version.created_by,
            "note": "",
            "can_view_note": True,
        }
        for version in TextVersion.objects.filter(document__post=post, state=TextVersion.State.FINAL)
        .defer("content")
        .select_related("created_by", "document__platform_post__social_account__jrc_channel")
    )
    history.extend(
        {
            "kind": "text",
            "created_at": event.created_at,
            "actor": event.user,
            "label": f"{event.version.document.get_kind_display()} V{event.version.number} name changed from “{event.old_name or 'None'}” to “{event.new_name or 'None'}”",
            "note": "",
            "can_view_note": True,
        }
        for event in TextVersionNameChange.objects.filter(version__document__post=post).select_related(
            "user", "version__document"
        )
    )
    history.extend(
        {
            "kind": "category",
            "created_at": event.created_at,
            "actor": event.user,
            "label": f"Category changed from “{event.old_name or 'None'}” to “{event.new_name or 'None'}”",
            "note": "",
            "can_view_note": True,
        }
        for event in ContentCategoryChange.objects.filter(post=post).select_related("user")
    )

    version_actions = {
        "duplicate": "Created new",
        "latest": "Made latest",
        "trash": "Moved to Trash",
        "restore": "Restored",
        "purge": "Permanently deleted",
    }
    history.extend(
        {
            "kind": "text_version",
            "created_at": event.created_at,
            "actor": event.user,
            "label": f"{version_actions.get(event.action, event.action)} {event.kind.title()} V{event.number}"
            + (f" · {event.output_label}" if event.output_label else ""),
            "note": "",
            "can_view_note": True,
        }
        for event in TextVersionEvent.objects.filter(post=post).select_related("user").order_by("-created_at")[:100]
    )
    history.sort(key=lambda item: item["created_at"], reverse=True)

    video_context = {}
    if active_tab == "content" and output and not unavailable_output:
        from apps.jrc_video.presentation import content_panel

        from .services import may_resubmit_output

        video_context = content_panel(post, request.user, membership, output, request.GET, return_to)
        video_context["can_submit_output"] = not pending and may_resubmit_output(output, membership)
    approval_ctx = {}
    if active_tab == "approval":
        try:
            outputs, output, approval_ctx = approval_context(
                post,
                request.user,
                membership,
                output_key,
                can_view_internal_notes=can_view_internal_notes,
                return_to=return_to,
            )
        except Post.DoesNotExist as exc:
            raise Http404 from exc
    shotlist_ctx = {}
    if active_tab == "shotlist":
        shotlist_ctx = _shotlist_context(
            post,
            membership,
            focus=request.GET.get("focus", ""),
            output_format=request.GET.get("format", ""),
            return_to=return_to,
        )
    publish_channels = []
    can_publish = not pending and can_publish_directly(membership)
    if active_tab == "publish":
        from apps.jrc_video.presentation import content_outputs

        carousel_outputs = {
            row["output"].pk: row for row in content_outputs(post, request.user, membership, outputs=outputs)
        }
        from apps.jrc_video.models import VideoAccount, VideoAsset, VideoProject, VideoVersion

        video_project = VideoProject.objects.filter(workspace=workspace).first()
        preview_ready = video_project and VideoAccount.objects.filter(user=request.user).exists()

        videos = {
            item.platform_post_id: item
            for item in VideoAsset.objects.filter(platform_post__post=post).select_related("final_version")
        }
        publications = {
            item.platform_post_id: item
            for item in ManualPublication.objects.filter(platform_post__post=post).select_related("published_by")
        }
        for variant in outputs:
            account = variant.social_account
            video = videos.get(variant.pk)
            publication = publications.get(variant.pk)
            carousel_output = carousel_outputs[variant.pk]
            caption = carousel_output["caption"]
            content = [row["item"] for row in carousel_output["items"]]
            timing = variant.publication_timing
            publication_date = output_date(variant)
            scheduled_at = publication_date.at
            if scheduled_at:
                scheduled_at = timezone.localtime(scheduled_at, ZoneInfo(workspace.effective_timezone or "UTC"))
            video_final = bool(
                video and video.final_version_id and video.final_version.status == VideoVersion.Status.READY
            )
            # P1-B27: the approval workflow, caption and final video come from the shared rule, both for
            # what is offered and for the reasons shown next to an unavailable action.
            schedule_blocker = publication_blocker(variant, membership)
            may_queue = not pending and can_schedule(membership) and channel_enabled(account) and variant == output
            may_schedule = (
                not pending and can_schedule(membership) and channel_enabled(account) and variant.is_manual_output
            )
            posting_queues = list(account.queues.filter(workspace=workspace, is_active=True)) if may_queue else []
            slot_blocker = posting_slot_blocker(variant, membership) if posting_queues else ""
            date_action = ""
            if not pending and drop_refusal(variant, membership, date_only=True) is None:
                if not scheduled_at:
                    date_action = "propose_output_date"
                elif timing.proposed and not publication_date.published:
                    date_action = "change_proposed_output_date"
                else:
                    date_action = "change_output_date"
            can_confirm_manual = (
                may_schedule
                and not schedule_blocker
                and not publication_date.published
                and (bool(date_action) or not variant.manually_scheduled)
            )
            missing = missing_for_publication(
                variant, caption=caption, video=video, content=content, membership=membership
            )
            download_missing = missing_for_publication(
                variant, caption=caption, video=video, download=True, content=content, membership=membership
            )
            publish_channels.append(
                {
                    "variant": variant,
                    "content": carousel_output,
                    "label": variant.output_title,
                    "caption": caption,
                    "scheduled_at": scheduled_at,
                    "can_schedule": bool(date_action) or can_confirm_manual,
                    "date_action": date_action,
                    "date_revision": date_revision(variant),
                    "date": publication_date,
                    "can_confirm_manual": can_confirm_manual,
                    "schedule_blocker": schedule_blocker if may_schedule and publication is None else "",
                    "posting_queues": posting_queues if not slot_blocker else (),
                    "slot_blocker": slot_blocker if not variant.is_manual_output and publication is None else "",
                    "date_open": date_target == str(variant.pk)
                    or (request.GET.get("change_date") == "1" and variant == output),
                    "date_error": date_error if date_target == str(variant.pk) else "",
                    "date_form": date_form
                    if date_form is not None and date_target == str(variant.pk)
                    else PublicationDateForm(
                        initial={"scheduled_at": scheduled_at.strftime("%Y-%m-%dT%H:%M") if scheduled_at else ""},
                        auto_id=f"date-{variant.pk}-%s",
                    ),
                    "preview_path": (
                        f"/projects/{video_project.ff_project_id}/assets/{video.ff_asset_id}"
                        f"?embed=1&version={video.final_version.ff_version_id}"
                    )
                    if preview_ready and video_final
                    else "",
                    "poster_url": reverse(
                        "jrc_video:version_poster",
                        kwargs={"workspace_id": workspace.id, "post_id": post.id, "version_id": video.final_version_id},
                    )
                    if preview_ready and video_final
                    else "",
                    "video_final": video_final,
                    "video_number": video.final_version.number if video_final else None,
                    "has_video": bool(video),
                    "published": publication_date.published,
                    "manual_publication": publication,
                    "publication_url": publication.post_url if publication else "",
                    "can_mark": can_publish and not schedule_blocker and not missing,
                    "can_publish": can_publish,
                    "missing": missing,
                    "download_missing": download_missing,
                    "download_url": reverse(
                        "jrc_video:final_download",
                        kwargs={"workspace_id": workspace.id, "post_id": post.id, "platform_post_id": variant.id},
                    )
                    if can_download_final(membership, variant, caption=caption, video=video, content=content)
                    else "",
                }
            )
    # P2-B08: switching tabs asks only for the panel (content-tabs.js); a direct visit gets the whole page.
    fragment = request.method == "GET" and request.headers.get("X-JRC-Tab") == "1"
    from .board_actions import can_approve_now
    from .board_actions import stage_moves as allowed_stage_moves

    # P2-B25 (JRC-48): the Stage field offers what a drag on the board would.
    stage_moves = [] if fragment or pending else allowed_stage_moves(post, membership)
    response = render(
        request,
        "jrc_production/_detail_panel.html" if fragment else "jrc_production/content_detail.html",
        {
            **video_context,
            **approval_ctx,
            **shotlist_ctx,
            "workspace": workspace,
            "post": post,
            "pipeline_stage": pipeline_stage(post),
            "pipeline_stage_label": PipelineStage(post.jrc_production.pending_stage or pipeline_stage(post)).label
            if pending
            else PipelineStage(pipeline_stage(post)).label,
            "stage_choices": PipelineStage.choices,
            "can_plan_pending": pending and PipelineStage.READY in initial_stages(membership),
            "pending_stage_choices": [(value, PipelineStage(value).label) for value in initial_stages(membership)]
            if pending and not fragment
            else [],
            "pending_stage": (post.jrc_production.pending_stage or pipeline_stage(post)) if pending else "",
            "pending_date": post.publication_timing.at if pending else None,
            "stage_moves": stage_moves,
            "can_approve_stage": not pending and can_approve_now(post, membership, stage_moves),
            "active_tab": active_tab,
            "text_colors": TEXT_COLORS,
            "script_platforms": PlatformCredential.Platform.values if active_tab == "script" else (),
            "custom_color_slots": range(1, WorkspaceTextColors.SLOTS + 1),
            "highlight_colors": HIGHLIGHT_COLORS,
            "custom_highlight_colors": text_services.workspace_highlight_colors(workspace.pk),
            "tab_links": [
                (tab, tab_query(tab, output=output.pk if output and tab in OUTPUT_TABS else None, return_to=return_to))
                for tab in TABS
            ],
            "output_tab_names": OUTPUT_TABS,
            "return_to": return_to,
            "detail_url": request.path,
            "detail_tab_query": tab_query(active_tab, output=output.pk if output else None, return_to=return_to),
            "tab_outputs": outputs,
            "output_links": output_tabs(
                outputs,
                output,
                active_tab,
                return_to,
                marks=output_marks(outputs) if active_tab == "approval" else None,
            ),
            "selected_output": output,
            "unavailable_output": unavailable_output,
            "unavailable_enabled": unavailable_output and channel_enabled(unavailable_output.social_account),
            "history": history[:100],
            "empty_initial_text": TextVersion.objects.filter(
                document__post=post, document__kind=active_tab, state=TextVersion.State.FINAL, number=1, text=""
            ).exists()
            if active_tab in {"concept", "script"}
            else False,
            "can_view_internal_notes": can_view_internal_notes,
            "can_edit_posts": text_services.can_edit_text(post, membership),
            "comments": comments,
            "visible_comments": visible_comments,
            "can_resolve_comments": can_moderate_comments(membership),
            "can_comment": can_comment(membership),
            "comment_visibility_default": (
                PostComment.Visibility.EXTERNAL if external_comment_audience else PostComment.Visibility.INTERNAL
            ),
            "is_client": external_comment_audience,
            "can_edit_captions": can_edit_captions,
            "can_rename": can_rename_content(post, membership),
            "channel_error": channel_error,
            "needs_channel": active_tab in {"content", "caption", "publish"}
            and not caption_channels
            and not post.platform_posts.exists(),
            "caption_channels": caption_channels,
            "caption_error": caption_error,
            "publish_channels": publish_channels,
            "can_publish": can_publish,
            "board_url": _board_url(request),
            "can_delete": can_trash_content(membership, post, list(post.platform_posts.all())),
            "can_view_trash": can_view_trash(membership),
            "trash_count": content_trash_count(post, membership) if not fragment else 0,
            # P2-B51: started on the New content page, not created yet (Create content / Cancel).
            "new_draft": not fragment and new_content_drafts.is_draft(request, post),
            **_channel_tags_context(post, membership, return_to),
        },
    )
    # The panel and the page share one address: a cache must never answer one with the other.
    patch_vary_headers(response, ["X-JRC-Tab"])
    if pending or fragment:
        add_never_cache_headers(response)
    if fragment:
        response["X-JRC-Tab"] = active_tab
    return response


def _channel_tags_context(post, membership, return_to):
    """The formats table and its controls in the detail header."""
    return {
        "can_trash_outputs": can_move_to_trash(post, membership),
        "can_manage_channels": can_manage_channels(post, membership),
        "can_add_outputs": pipeline_stage(post) != PipelineStage.PUBLISHED,
        "addable_outputs": addable_outputs(post),
        "content_outputs": sorted(post.platform_posts.all(), key=lambda variant: variant.output_sort_key),
        "format_rows": _format_rows(post, membership, return_to),
    }


def _header_date_action(row):
    if row.at is None:
        return "propose_output_date"
    if row.output.publication_timing.proposed and not row.published:
        return "change_proposed_output_date"
    return "change_output_date"


def _format_rows(post, membership, return_to):
    """Each format's destinations, date state and permitted date change."""
    tags = []
    for row in content_output_dates(post):
        action = _header_date_action(row) if drop_refusal(row.output, membership, date_only=True) is None else ""
        links = {
            tab: tab_query(tab, output=row.output.pk if tab != "script" else None, return_to=return_to)
            for tab in ("script", "content", "thumbnails", "approval", "publish")
        }
        links["script"] += f"#script-output-{row.output.pk}"
        tags.append(
            {
                "output": row.output,
                "date": row,
                "action": action,
                "can_clear": is_clearable_date_proposal(row.output),
                "revision": date_revision(row.output),
                "links": links,
            }
        )
    return tags


def _json_body(request):
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise ValidationError("Send a valid JSON object.") from exc
    if not isinstance(data, dict):
        raise ValidationError("Send a valid JSON object.")
    return data


@login_required
@require_http_methods(["GET", "POST"])
def channels(request, workspace_id, post_id):
    """Add or remove a channel of the content from its tags, without a page load (P2-B08).

    The same services and rules as the detail form (``add_content_channel``/``remove_content_channel``);
    answers with the re-rendered tags so the page shows exactly what is stored.
    """
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    membership = effective_workspace_membership(request.user, workspace)
    if membership is None:
        raise Http404
    post = get_object_or_404(Post.objects.filter(workspace=workspace), pk=post_id)
    action = request.POST.get("action")
    if request.method == "POST":
        allowed = (
            can_move_to_trash(post, membership) if action == "remove_channel" else can_manage_channels(post, membership)
        )
        if not allowed:
            return JsonResponse({"error": "You cannot change channels for this content."}, status=403)
    status, message = 200, ""
    undo = None
    try:
        if request.method == "GET":
            pass
        elif action == "add_channel":
            account_id, output_format = parse_output_choice(request.POST.get("channel"))
            account = SocialAccount.objects.filter(pk=account_id, workspace=workspace).first()
            if account is None:
                raise ValidationError("Choose an enabled channel of this client.")
            add_content_channel(post, account.pk, request.user, output_format)
            message = "Output added."
        elif action == "remove_channel":
            variant = PlatformPost.objects.filter(pk=request.POST.get("platform_post"), post=post).first()
            if variant is None:
                raise ValidationError("This channel is no longer part of the content. Reload the page.")
            output = remove_content_channel(post, variant.pk, request.user)
            message = "Output moved to Trash."
            undo = trash_ticket("output", post, output, membership)
        elif action == "rename_output":
            rename_output(post, request.POST.get("platform_post"), request.user, request.POST.get("output_name"))
            message = "Output name saved."
        else:
            return HttpResponseBadRequest("Unknown action.")
    except ValidationError as exc:
        status, message = 400, " ".join(exc.messages)
    except PermissionDenied as exc:
        status, message = 403, str(exc) or "You cannot change channels for this content."
    post = Post.objects.prefetch_related(
        Prefetch(
            "platform_posts",
            queryset=PlatformPost.objects.select_related(
                "social_account__jrc_channel", "jrc_publication", "manual_schedule_recorded_by"
            ),
        )
    ).get(pk=post.pk)
    detail_url = reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.pk, "post_id": post.pk})
    return_to = detail_return_to(request, detail_url)
    html = render_to_string(
        "jrc_production/_channel_tags.html",
        {
            "post": post,
            "workspace": workspace,
            "detail_url": detail_url,
            "detail_tab_query": tab_query(
                request.POST.get("tab", ""),
                output=request.POST.get("output"),
                return_to=return_to,
            ),
            **_channel_tags_context(post, membership, return_to),
        },
        request=request,
    )
    key = "message" if status == 200 else "error"
    return JsonResponse(
        {
            "html": html,
            "trash_count": content_trash_count(post, membership),
            "undo": undo,
            key: message,
        },
        status=status,
    )


@login_required
@require_POST
def caption_autosave(request, workspace_id, post_id, platform_post_id):
    """Automatic saving of one channel caption (P2-B08); the version rule is in ``autosave_caption``."""
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    membership = effective_workspace_membership(request.user, workspace)
    if membership is None:
        raise Http404
    post = get_object_or_404(Post.objects.filter(workspace=workspace), pk=post_id)
    variant = get_object_or_404(PlatformPost, pk=platform_post_id, post=post)
    if not text_services.can_edit_text(post, membership):
        return JsonResponse({"error": "You cannot edit captions for this content."}, status=403)
    try:
        data = _json_body(request)
        base = data.get("base") or None
        if (
            base is not None
            and not TextVersion.objects.filter(
                pk=base, document__platform_post=variant, document__kind=TextDocument.Kind.CAPTION, state="final"
            ).exists()
        ):
            raise ConflictError("This caption changed in another place. Reload the text.")
        result = text_services.autosave_caption(
            post.pk,
            variant.pk,
            request.user,
            data.get("text"),
            base_version_id=base,
            revision=data.get("revision"),
            device=data.get("device"),
        )
    except ConflictError as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    except ValidationError as exc:
        return JsonResponse({"error": " ".join(exc.messages)}, status=400)
    except (TypeError, ValueError):
        return JsonResponse({"error": "Send a valid JSON object."}, status=400)
    post = Post.objects.select_related("workspace").get(pk=post.pk)
    item = next(
        (item for item in _caption_channels(post) if item["variant"] and item["variant"].pk == variant.pk), None
    )
    version, concurrent = result.version, result.concurrent
    return JsonResponse(
        {
            "version": {
                "id": str(version.pk),
                "number": version.number,
                "revision": version.revision,
                "label": " · ".join(
                    (
                        f"V{version.number}" + (f" – {version.name}" if version.name else ""),
                        version.created_by.display_name if version.created_by else "Former member",
                        date_format(timezone.localtime(version.finalized_at), "M j, Y · g:i A"),
                    )
                ),
            }
            if version
            else None,
            "created": result.created,
            "changed": result.changed,
            "concurrent": {
                "number": concurrent.number,
                "author": concurrent.created_by.display_name if concurrent.created_by else "Former member",
            }
            if concurrent
            else None,
            "notice": review_return_notice(result.returned, "caption"),
            "hint": item["reopens_review"] if item else "",
            "versions_html": render_to_string(
                "jrc_production/_caption_versions.html",
                {"item": item, "workspace": workspace, "post": post, "can_edit_captions": True},
                request=request,
            )
            if item
            else "",
        }
    )


_SHOTLIST_HISTORY_LABELS = {
    ShotlistChange.Action.ADDED: 'Added "{text}" to the shotlist',
    ShotlistChange.Action.DONE: 'Checked off "{text}" in the shotlist',
    ShotlistChange.Action.UNDONE: 'Unchecked "{text}" in the shotlist',
    ShotlistChange.Action.DELETED: 'Removed "{text}" from the shotlist',
}


def _shotlist_context(
    post, membership, *, focus="", error="", new_text="", new_note="", output_format="", return_to=""
):
    formats = shotlist_services.shotlist_choices(post, include_trashed=can_view_trash(membership))
    try:
        current = shotlist_services.clean_format(post, output_format, formats)
    except ValidationError:
        current = next(iter(formats), "")
    items = shotlist_services.items_for(post, current, formats=formats)
    done, total = shotlist_services.progress(items)
    content = [{"id": str(item.pk), "text": item.text, "note": item.note, "done": item.is_done} for item in items]
    return {
        "shotlist_formats": [
            {
                "value": value,
                "label": label,
                "url": tab_query("shotlist", output_format=value, return_to=return_to),
            }
            for value, label in formats.items()
        ],
        "shotlist_format": current,
        "shotlist_comment_version": shotlist_services.current_version(post, current, content=content),
        "shotlist_comment_state": shotlist_services.state_token(post, current, content),
        "shotlist_format_label": formats.get(current, ""),
        "shotlist_items": items,
        "shotlist_done": done,
        "shotlist_total": total,
        "can_edit_shotlist": shotlist_services.can_edit_shotlist(post, membership)
        and not shotlist_services.is_archived(post, current),
        "shotlist_focus": focus,
        "shotlist_error": error,
        "shotlist_new_text": new_text,
        "shotlist_new_note": new_note,
        "shotlist_max_text": shotlist_services.MAX_TEXT,
        "shotlist_max_note": shotlist_services.MAX_NOTE,
    }


@login_required
@require_POST
def shotlist_action(request, workspace_id, post_id):
    """Add, edit, check off, reorder or delete a shotlist item (P1-B09).

    A plain form post redirects back to the tab. The tab's script sends ``X-JRC-Shotlist: 1`` and gets
    the re-rendered list instead, so ticking items on a phone does not reload the page.
    """
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    membership = effective_workspace_membership(request.user, workspace)
    if membership is None:
        raise Http404
    post = get_object_or_404(Post.objects.select_related("workspace"), pk=post_id, workspace=workspace)
    action = request.POST.get("action", "")
    item_id = request.POST.get("item", "")
    text, note = request.POST.get("text"), request.POST.get("note")
    output_format = request.POST.get("output_format", "")
    focus, error, status = "", "", 200
    if action == "update" and request.headers.get("X-JRC-Shotlist-Autosave") == "1":
        # P2-B08: editing right in the text saves automatically and answers with JSON, so the list is
        # not redrawn under the person typing.
        try:
            item = shotlist_services.update_item(post, item_id, request.user, text=text, note=note)
        except shotlist_services.ItemNotFoundError as exc:
            return JsonResponse({"error": str(exc)}, status=409)
        except ValidationError as exc:
            return JsonResponse({"error": " ".join(exc.messages)}, status=400)
        except PermissionDenied as exc:
            return JsonResponse({"error": str(exc) or "You cannot edit this shotlist."}, status=403)
        who = item.updated_by.display_name or item.updated_by.email if item.updated_by else ""
        version = shotlist_services.current_version(post, shotlist_services.list_key(item))
        return JsonResponse(
            {
                "text": item.text,
                "note": item.note,
                "comment_version": str(version.pk) if version else "",
                "comment_state": shotlist_services.state_token(post, shotlist_services.list_key(item)),
                "meta": f"{'Checked off' if item.is_done else 'Updated'} by {who} · "
                f"{date_format(timezone.localtime(item.updated_at), 'M j, g:i A')}"
                if who
                else "",
            }
        )
    try:
        if action == "add":
            shotlist_services.add_item(post, request.user, text or "", note or "", output_format=output_format)
            focus = "add"
        elif action == "update":
            shotlist_services.update_item(post, item_id, request.user, text=text, note=note)
            focus = f"item-{item_id}"
        elif action == "done":
            shotlist_services.update_item(post, item_id, request.user, is_done=request.POST.get("done") == "1")
            focus = f"item-{item_id}"
        elif action in ("up", "down"):
            shotlist_services.move_item(post, item_id, request.user, offset=-1 if action == "up" else 1)
            focus = f"item-{item_id}"
        elif action == "delete":
            shotlist_services.delete_item(post, item_id, request.user)
            focus = "add"
        else:
            return HttpResponseBadRequest("Unknown action.")
    except shotlist_services.ItemNotFoundError as exc:
        error, status = str(exc), 409
    except ValidationError as exc:
        error, status = " ".join(exc.messages), 400
    detail_url = reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.id, "post_id": post.id})
    return_to = detail_return_to(request, detail_url)
    if request.headers.get("X-JRC-Shotlist") == "1":
        context = _shotlist_context(
            post,
            membership,
            focus=focus,
            error=error,
            new_text=(text or "") if error and action == "add" else "",
            new_note=(note or "") if error and action == "add" else "",
            output_format=output_format,
            return_to=return_to,
        )
        return render(
            request, "jrc_production/_shotlist.html", {**context, "workspace": workspace, "post": post}, status=status
        )
    if error:
        messages.error(request, error)
    query = tab_query("shotlist", output_format=output_format if not error else "", return_to=return_to)
    if focus == "add" and not error:
        # No fragment here: browsers skip autofocus when the URL targets an element.
        return redirect(f"{detail_url}{query}&focus=add")
    anchor = f"#shotlist-{focus}" if focus and not error else "#shotlist"
    return redirect(f"{detail_url}{query}{anchor}")


@login_required
@require_POST
def mark_published(request, workspace_id, post_id):
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    post = get_object_or_404(Post, pk=post_id, workspace=workspace)
    require_created(post)
    try:
        mark_published_manually(
            post,
            request.POST.get("platform_post", ""),
            request.user,
            post_url=request.POST.get("post_url", ""),
        )
    except (PermissionDenied, ValidationError) as exc:
        if isinstance(exc, PermissionDenied):
            raise
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, "Channel marked as published.")
    detail_url = reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.id, "post_id": post.id})
    output_key = request.POST.get("platform_post", "")
    output = output_key if _UUID_RE.fullmatch(output_key) else None
    return redirect(detail_url + tab_query("publish", output=output, return_to=detail_return_to(request, detail_url)))


def _comment_post_for_member(request, workspace_id, post_id):
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    membership = effective_workspace_membership(request.user, workspace)
    if membership is None:
        # The same answer RBACMiddleware gives a stranger on every jrc_* URL (P2-FABLE).
        raise Http404
    post = get_object_or_404(Post, pk=post_id, workspace=workspace)
    return workspace, post


def _comments_redirect(workspace, post):
    return redirect(
        reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.id, "post_id": post.id})
        + "?tab=discussion"
    )


@login_required
@require_POST
def add_content_comment(request, workspace_id, post_id):
    workspace, post = _comment_post_for_member(request, workspace_id, post_id)
    body = request.POST.get("body", "").strip()
    if not body:
        messages.error(request, "Write a comment before sending it.")
    else:
        try:
            comment_services.create_comment(
                post=post,
                author=request.user,
                body=body,
                visibility=request.POST.get("visibility"),
            )
        except (ValueError, PermissionError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Comment added.")
    return _comments_redirect(workspace, post)


@login_required
@require_POST
def reply_to_content_comment(request, workspace_id, post_id, comment_id):
    workspace, post = _comment_post_for_member(request, workspace_id, post_id)
    body = request.POST.get("body", "").strip()
    if not body:
        messages.error(request, "Write a reply before sending it.")
    else:
        try:
            comment_services.create_comment(
                post=post,
                author=request.user,
                body=body,
                parent_id=comment_id,
            )
        except (ValueError, PermissionError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Reply added.")
    return _comments_redirect(workspace, post)


@login_required
@require_POST
def resolve_content_comment(request, workspace_id, post_id, comment_id):
    workspace, post = _comment_post_for_member(request, workspace_id, post_id)
    try:
        comment_services.resolve_comment(
            comment_id,
            request.user,
            workspace,
            resolved=request.POST.get("resolved") == "true",
        )
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Comment thread updated.")
    return _comments_redirect(workspace, post)


@login_required
@require_POST
def approval_decision(request, workspace_id, post_id):
    """Decide on the publication revision shown in the Approval tab."""
    workspace, post = _comment_post_for_member(request, workspace_id, post_id)
    require_created(post)
    decision = request.POST.get("decision", "")
    target = request.POST.get("platform_post", "")
    revision = request.POST.get("expected_revision", "")
    output_query = ""
    try:
        if decision == "approve_all":
            expected = {}
            for value in request.POST.getlist("output"):
                key, _sep, output_revision = value.partition(":")
                if not key or not output_revision or key in expected:
                    raise ValidationError("Refresh the Approval tab and try again.")
                expected[key] = output_revision
            if not expected:
                raise ValidationError("Refresh the Approval tab and try again.")
            approved = list(approve_all_outputs(post, request.user, expected=expected))
            waiting_client = sum(1 for output in approved if output.status == "pending_client")
            count = len(approved)
            noun = "output" if count == 1 else "outputs"
            if waiting_client == count:
                messages.success(
                    request, f"Approved {count} {noun} by the team. Now they wait for the client's approval."
                )
            elif waiting_client:
                messages.success(
                    request,
                    f"Approved {count} {noun}. {waiting_client} of them now wait for the client's approval.",
                )
            else:
                messages.success(request, f"Approved {count} {noun}. Thank you.")
        elif target and decision == "resubmit":
            from .services import resubmit_output

            output_query = target
            output = resubmit_output(
                post, target, request.user, expected_status=request.POST.get("expected_status", "")
            )
            messages.success(request, f"Sent {output.output_title} to review.")
        elif decision in {"approve", "request_changes"}:
            from .approval import approves_on_behalf

            if not target:
                raise ValidationError("Refresh the Approval tab and try again.")
            output_query = target
            on_behalf = approves_on_behalf(post, request.workspace_membership, {request.POST.get("expected_status")})
            output = decide_output(
                post,
                target,
                request.user,
                decision,
                expected_status=request.POST.get("expected_status", ""),
                expected_revision=revision,
                comment=request.POST.get("comment", ""),
            )
            title = output.output_title
            if decision == "request_changes":
                messages.success(request, f"Changes requested for {title}. The team can see your comment.")
            elif output.status == "pending_client":
                messages.success(request, f"Approved by the team: {title}. It now waits for the client's approval.")
            elif on_behalf:
                messages.success(request, f"Approved on behalf of the client: {title}.")
            else:
                messages.success(request, f"Approved: {title}. Thank you.")
        else:
            return HttpResponseBadRequest("Unknown decision.")
    except Post.DoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    detail_url = reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.id, "post_id": post.id})
    query = tab_query(
        "approval",
        output=output_query if _UUID_RE.fullmatch(output_query) else None,
        return_to=detail_return_to(request, detail_url),
    )
    return redirect(detail_url + query)
