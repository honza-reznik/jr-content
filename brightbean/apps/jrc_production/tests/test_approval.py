"""Client approval on the content detail (F7-B02): card, decisions, history, "Waiting for you"."""

import uuid
from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import ApprovalAction, PostComment
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import (
    available_moves,
    can_decide,
    create_content,
    move_content,
    pipeline_stage,
    request_content_changes,
)
from apps.jrc_texts import services as texts
from apps.jrc_video.models import VideoAsset, VideoVersion
from apps.members.models import CustomRole, WorkspaceMembership
from apps.notifications.models import EventType, Notification
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db

SINGLE = "required_internal"
TWO_STAGE = "required_internal_and_client"


def make_user(email, name):
    return User.objects.create_user(email=email, password="testpass123", name=name, tos_accepted_at=timezone.now())


def join(workspace, user, role, custom=None):
    return WorkspaceMembership.objects.update_or_create(
        workspace=workspace, user=user, defaults={"workspace_role": role, "custom_role": custom}
    )[0]


@pytest.fixture
def team(workspace, user):
    return user  # owner of the workspace


@pytest.fixture
def manager(workspace):
    person = make_user("manager@example.test", "Mia Manager")
    join(workspace, person, "manager")
    return person


@pytest.fixture
def ella(workspace):
    person = make_user("ella@example.test", "Ella")
    join(workspace, person, "client")
    return person


@pytest.fixture
def viewer(workspace):
    person = make_user("viewer@example.test", "Vic Viewer")
    join(workspace, person, "viewer")
    return person


@pytest.fixture
def content(workspace, team):
    create_manual_channel(workspace, "instagram", "Ella Instagram")
    post = create_content(
        workspace,
        "Ella garden reel",
        team,
        social_account_ids=workspace.social_accounts.filter(jrc_channel__is_enabled=True).values_list("pk", flat=True),
    )
    document = texts.create_document(post.pk, team, markdown="SCENE ONE: Ella waters the roses.")
    draft = texts.edit(document.versions.get(state="final").pk, team)
    texts.save(draft.pk, team, expected_revision=0, markdown="SCENE ONE: Ella waters the roses at dawn.")
    post.internal_notes = "TEAM ONLY: budget is tight"
    post.save(update_fields=["internal_notes", "updated_at"])
    return post


def set_mode(workspace, mode):
    Workspace.objects.filter(pk=workspace.pk).update(approval_workflow_mode=mode)
    workspace.refresh_from_db()


def to_review(post, user):
    return move_content(post, "review", user, expected_stage="idea")


def to_client_review(post, user):
    set_mode(post.workspace, TWO_STAGE)
    to_review(post, user)
    return move_content(post, "approved", user, expected_stage="review")


def login(user):
    client = Client()
    client.force_login(user)
    return client


def detail_url(post, tab="approval"):
    return (
        reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.id})
        + f"?tab={tab}"
    )


def decide_url(post):
    return reverse("jrc_production:approval_decision", kwargs={"workspace_id": post.workspace_id, "post_id": post.id})


def decision_form(browser, post, decision, comment=""):
    panel = browser.get(detail_url(post)).context["approval_panel"]
    return {
        "decision": decision,
        "platform_post": panel["output"].pk,
        "expected_status": panel["output"].status,
        "expected_revision": panel["revision"] or "unavailable",
        "comment": comment,
    }


def decide(user, post, decision, comment=""):
    browser = login(user)
    return browser.post(decide_url(post), decision_form(browser, post, decision, comment), follow=True)


@pytest.mark.parametrize("actor_role", ["client", "manager"])
def test_change_request_is_one_shared_comment_and_one_decision_alert(
    workspace, team, manager, ella, content, actor_role
):
    set_mode(workspace, SINGLE)
    # Multiple channels still produce a single shared comment for the content.
    from apps.composer.models import PlatformPost

    PlatformPost.objects.create(
        post=content, social_account=create_manual_channel(workspace, "youtube", "Garden shorts")
    )
    if actor_role == "client":
        to_client_review(content, team)
    else:
        to_review(content, team)
    Notification.objects.all().delete()
    actor = ella if actor_role == "client" else manager
    feedback = "Please shorten the ending. @test"
    browser = login(actor)
    form = decision_form(browser, content, "request_changes", comment=feedback)
    response = browser.post(decide_url(content), form, follow=True)
    assert response.status_code == 200
    comment = PostComment.objects.get(post=content)
    assert comment.body.endswith(f": {feedback}") and comment.author == actor and comment.visibility == "external"
    assert ApprovalAction.objects.filter(post=content, action="changes_requested", comment=feedback).exists()
    for person in (team, ella):
        assert feedback in login(person).get(detail_url(content, "comments")).content.decode()
    assert feedback in login(team).get(detail_url(content, "history")).content.decode()
    assert feedback in login(actor).get(detail_url(content, "approval")).content.decode()
    alerts = Notification.objects.filter(user=team)
    assert alerts.count() == 1 and alerts.get().event_type == EventType.POST_CHANGES_REQUESTED
    assert not Notification.objects.filter(
        event_type__in=[EventType.CONTENT_CLIENT_COMMENT, EventType.COMMENT_MENTION]
    ).exists()
    # A repeated submission cannot add a comment or notify a second time.
    browser.post(decide_url(content), form)
    assert PostComment.objects.filter(post=content).count() == 1
    assert alerts.count() == 1


def test_shared_feedback_and_decision_roll_back_together(workspace, team, ella, content):
    set_mode(workspace, SINGLE)
    to_client_review(content, team)
    Notification.objects.all().delete()
    with (
        patch("apps.jrc_production.services.PostComment.objects.create", side_effect=RuntimeError("DB failure")),
        pytest.raises(RuntimeError),
    ):
        request_content_changes(content, ella, "Shorten the ending", expected_stage="review")
    assert statuses(content) == {"pending_client"}
    assert not PostComment.objects.filter(post=content).exists()
    assert not ApprovalAction.objects.filter(post=content, action="changes_requested").exists()
    assert not Notification.objects.exists()


def statuses(post):
    return set(post.platform_posts.values_list("status", flat=True))


# ---- AK1: the card -----------------------------------------------------------------------------


def test_card_summarizes_only_caption_and_final_video(workspace, team, ella, content):
    variant = content.platform_posts.get()
    texts.save_caption(content.pk, variant.pk, team, "Roses at dawn #garden")
    video = VideoAsset.objects.create(platform_post=variant, ff_asset_id=uuid.uuid4())
    VideoVersion.objects.create(video=video, number=1, ff_version_id=uuid.uuid4(), status="ready", duration_s=20)
    v2 = VideoVersion.objects.create(video=video, number=2, ff_version_id=uuid.uuid4(), status="ready", duration_s=26)
    video.final_version, video.final_by, video.final_at = v2, team, timezone.now()
    video.save()
    to_client_review(content, team)

    response = login(ella).get(detail_url(content))

    assert response.status_code == 200
    body = response.content.decode()
    # P2-B49: the approval shows the final video and caption for this output.
    assert "data-approval-content" in body
    assert "data-approval-script" not in body
    assert "Ella waters the roses at dawn." not in body
    assert "Roses at dawn #garden" in body
    assert 'data-final-number="2"' in body
    assert "Waiting for your decision on 1 output." in body
    assert 'name="decision" value="approve"' in body
    assert 'name="decision" value="request_changes"' in body
    assert "TEAM ONLY" not in body


def test_card_without_video_or_script_says_so(workspace, team, ella):
    create_manual_channel(workspace, "instagram", "Ella Instagram")
    post = create_content(
        workspace,
        "Empty idea",
        team,
        social_account_ids=workspace.social_accounts.filter(jrc_channel__is_enabled=True).values_list("pk", flat=True),
    )
    to_review(post, team)
    body = login(ella).get(detail_url(post)).content.decode()
    assert "data-approval-script" not in body
    assert "No content item yet. This output goes out with its caption only." in body


# ---- AK1/AK2: single stage ---------------------------------------------------------------------


def test_client_cannot_approve_in_team_only_mode(workspace, team, ella, content):
    set_mode(workspace, SINGLE)
    to_review(content, team)
    for decision in ("approve", "request_changes"):
        response = decide(ella, content, decision, comment="Client cannot skip team review")
        assert response.status_code == 403
    assert statuses(content) == {"pending_review"}
    assert not ApprovalAction.objects.filter(post=content, action__in=["approved", "changes_requested"]).exists()
    assert b'name="decision"' not in login(ella).get(detail_url(content)).content


def test_client_requests_changes_with_required_comment(workspace, team, ella, content):
    set_mode(workspace, SINGLE)
    to_client_review(content, team)

    empty = decide(ella, content, "request_changes", comment="   ")
    assert "Tell the team what to change" in empty.content.decode()
    assert statuses(content) == {"pending_client"}
    assert not ApprovalAction.objects.filter(post=content, action="changes_requested").exists()

    done = decide(ella, content, "request_changes", comment="Please cut the ending at 0:17.")
    assert "Changes requested for" in done.content.decode()
    assert statuses(content) == {"changes_requested"}
    action = ApprovalAction.objects.get(post=content, action="changes_requested")
    assert (action.user, action.comment, action.note_visibility) == (ella, "Please cut the ending at 0:17.", "external")
    # still shown as Review, with the request visible on the card for client and team
    assert pipeline_stage(content) == "review"
    for person in (ella, team):
        body = login(person).get(detail_url(content)).content.decode()
        assert "Please cut the ending at 0:17." in body
        assert "Your decision" not in body or person == team  # nothing pending for the client
    assert "Changes were requested" in login(ella).get(detail_url(content)).content.decode()


def test_changes_then_new_version_then_approval(workspace, team, ella, content):
    set_mode(workspace, SINGLE)
    to_client_review(content, team)
    decide(ella, content, "request_changes", comment="Shorter, please.")
    assert available_moves(content, WorkspaceMembership.objects.get(user=ella, workspace=workspace)) == []

    document = content.jrc_texts.get(kind="script")
    draft = texts.edit(document.versions.filter(state="final").latest("number").pk, team)
    texts.save(draft.pk, team, expected_revision=0, markdown="SCENE ONE: shorter.")
    move_content(content, "review", team, expected_stage="review")
    assert statuses(content) == {"pending_review"}
    decide(team, content, "approve")
    body = login(ella).get(detail_url(content)).content.decode()
    script = login(ella).get(reverse("jrc_texts:script", args=[workspace.pk, content.pk])).json()
    assert "Waiting for your decision." in body
    assert "SCENE ONE: shorter." in script["shown"]["content"]["content"][0]["content"][0]["text"]

    decide(ella, content, "approve")
    assert statuses(content) == {"approved"}
    history = login(team).get(detail_url(content, "history")).content.decode()
    assert "Changes Requested" in history and "Shorter, please." in history and "Approved" in history


def test_team_can_move_client_changes_to_editing_but_client_cannot(workspace, team, manager, ella, content):
    from django.core.exceptions import PermissionDenied

    set_mode(workspace, SINGLE)
    to_client_review(content, team)
    decide(ella, content, "request_changes", comment="Shorten the ending.")
    team_membership = WorkspaceMembership.objects.get(user=manager, workspace=workspace)
    client_membership = WorkspaceMembership.objects.get(user=ella, workspace=workspace)

    assert "editing" in available_moves(content, team_membership)
    assert available_moves(content, client_membership) == []
    with pytest.raises(PermissionDenied):
        move_content(content, "editing", ella, expected_stage="review")

    move_content(content, "editing", manager, expected_stage="review")
    content.refresh_from_db()
    assert pipeline_stage(content) == "editing"
    assert statuses(content) == {"draft"}


# ---- AK2: two-stage and permissions on the server ----------------------------------------------


def test_two_stage_client_decides_only_after_the_team(workspace, team, ella, content):
    set_mode(workspace, TWO_STAGE)
    to_review(content, team)
    membership = WorkspaceMembership.objects.get(user=ella, workspace=workspace)

    assert not can_decide(content, membership)
    page = login(ella).get(detail_url(content)).content.decode()
    assert "Your decision" not in page and "checking this first" in page
    for decision in ("approve", "request_changes"):
        response = decide(ella, content, decision, comment="x")
        assert response.status_code == 403
    assert statuses(content) == {"pending_review"}

    # the team decides first
    team_page = login(team).get(detail_url(content)).content.decode()
    assert "Your decision" in team_page and "client approves after you" in team_page
    decide(team, content, "approve")
    assert statuses(content) == {"pending_client"}
    assert "Waiting for the client" in login(team).get(detail_url(content)).content.decode()
    assert "Your decision" not in login(team).get(detail_url(content)).content.decode()
    assert decide(team, content, "approve").status_code == 403

    assert can_decide(content, membership)
    decide(ella, content, "approve")
    assert statuses(content) == {"approved"}


def test_custom_role_client_cannot_skip_team_stage(workspace, team, content):
    set_mode(workspace, TWO_STAGE)
    approver = CustomRole.objects.create(
        organization=workspace.organization,
        name="Client approver",
        permissions={"approve_posts": True, "create_posts": False},
    )
    client = make_user("custom-client@example.test", "Custom client")
    membership = join(workspace, client, "client", approver)
    to_review(content, team)

    assert not can_decide(content, membership)
    assert "Your decision" not in login(client).get(detail_url(content)).content.decode()
    for decision in ("approve", "request_changes"):
        response = decide(client, content, decision, comment="x")
        assert response.status_code == 403
    assert statuses(content) == {"pending_review"}
    assert "Waiting for you" not in board_html(client)

    decide(team, content, "approve")
    assert can_decide(content, membership)
    assert "Waiting for you" in board_html(client)


def test_two_stage_client_can_request_changes_after_the_team(workspace, team, ella, content):
    set_mode(workspace, TWO_STAGE)
    to_review(content, team)
    decide(team, content, "approve")
    decide(ella, content, "request_changes", comment="The caption is too long.")
    assert statuses(content) == {"changes_requested"}


@pytest.mark.parametrize("role", ["viewer", "editor", "contributor"])
def test_roles_without_approve_posts_cannot_decide(workspace, team, content, role):
    set_mode(workspace, SINGLE)
    person = make_user(f"{role}@example.test", role.title())
    join(workspace, person, role)
    to_review(content, team)
    page = login(person).get(detail_url(content))
    assert page.status_code == 200 and b"Your decision" not in page.content
    for decision in ("approve", "request_changes"):
        response = decide(person, content, decision, comment="x")
        assert response.status_code == 403
    assert statuses(content) == {"pending_review"}


def test_custom_role_follows_its_own_approve_permission(workspace, team, content):
    set_mode(workspace, SINGLE)
    to_review(content, team)
    allowed = CustomRole.objects.create(
        organization=workspace.organization, name="Approver", permissions={"approve_posts": True, "create_posts": False}
    )
    denied = CustomRole.objects.create(
        organization=workspace.organization, name="Looker", permissions={"approve_posts": False}
    )
    yes, no = make_user("yes@example.test", "Yes"), make_user("no@example.test", "No")
    join(workspace, yes, "editor", allowed)
    join(workspace, no, "editor", denied)
    assert decide(no, content, "request_changes", comment="Change it.").status_code == 403
    assert decide(yes, content, "request_changes", comment="Change it.").status_code == 200
    assert statuses(content) == {"changes_requested"}


def test_other_clients_member_cannot_see_or_decide(workspace, team, content):
    set_mode(workspace, SINGLE)
    to_review(content, team)
    other_org = Organization.objects.create(name="Other org")
    other_ws = Workspace.objects.create(organization=other_org, name="Other client")
    stranger = make_user("stranger@example.test", "Stranger")
    join(other_ws, stranger, "client")
    assert login(stranger).get(detail_url(content)).status_code == 404
    for decision in ("approve", "request_changes"):
        response = login(stranger).post(
            decide_url(content), {"decision": decision, "comment": "x", "expected_stage": "review"}
        )
        assert response.status_code == 404
    assert statuses(content) == {"pending_review"}


def test_decision_requires_login_csrf_and_known_action(workspace, team, ella, content):
    set_mode(workspace, SINGLE)
    to_review(content, team)
    assert Client().post(decide_url(content), {"decision": "approve"}).status_code == 302
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(ella)
    assert strict.post(decide_url(content), {"decision": "approve", "expected_stage": "review"}).status_code == 403
    assert login(ella).get(decide_url(content)).status_code == 405
    assert login(ella).post(decide_url(content), {"decision": "reject", "expected_stage": "review"}).status_code == 400
    assert statuses(content) == {"pending_review"}


def test_double_submit_and_stale_page_are_refused(workspace, team, ella, content):
    set_mode(workspace, SINGLE)
    to_client_review(content, team)
    browser = login(ella)
    form = decision_form(browser, content, "approve")
    browser.post(decide_url(content), form)
    again = browser.post(decide_url(content), form, follow=True)
    assert "This output changed" in again.content.decode()
    assert ApprovalAction.objects.filter(post=content, action="approved", user=ella).count() == 1
    # content that is no longer in review cannot get a change request either
    stale = decide(ella, content, "request_changes", comment="Too late")
    assert "not waiting for a decision" in stale.content.decode()
    assert statuses(content) == {"approved"}


def test_service_refuses_changes_on_draft_and_archived_client(workspace, team, ella, content):
    with pytest.raises(Exception, match="not waiting for a decision"):
        request_content_changes(content, ella, "Change", expected_stage="idea")
    set_mode(workspace, SINGLE)
    to_review(content, team)
    Workspace.objects.filter(pk=workspace.pk).update(is_archived=True)
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        request_content_changes(content, ella, "Change", expected_stage="review")


# ---- AK3: history who and when, visibility by the actor's role at that time --------------------


def test_history_shows_who_when_and_respects_note_visibility(workspace, team, manager, ella, content):
    set_mode(workspace, TWO_STAGE)
    to_review(content, team)
    decide(manager, content, "request_changes", comment="TEAM NOTE: legal wants a disclaimer.")
    move_content(content, "review", team, expected_stage="review")
    decide(team, content, "approve")
    decide(ella, content, "request_changes", comment="CLIENT NOTE: lighter music.")

    client_history = login(ella).get(detail_url(content, "history")).content.decode()
    team_history = login(team).get(detail_url(content, "history")).content.decode()
    assert "CLIENT NOTE: lighter music." in client_history and "CLIENT NOTE: lighter music." in team_history
    assert "TEAM NOTE" not in client_history and "TEAM NOTE" in team_history
    assert "Ella" in client_history and "Mia Manager" in team_history
    # the card repeats the latest decision with the same visibility rule
    card = login(ella).get(detail_url(content)).content.decode()
    assert "Latest decision" in card and "CLIENT NOTE: lighter music." in card and "TEAM NOTE" not in card

    # a later change of the author's role does not change what was recorded
    join(workspace, ella, "manager")
    join(workspace, manager, "client")
    assert "TEAM NOTE" not in login(manager).get(detail_url(content, "history")).content.decode()


# ---- AK4: "Waiting for you" --------------------------------------------------------------------


def board_html(person, **query):
    return login(person).get(reverse("jrc_production:board"), query).content.decode()


def test_waiting_for_you_lists_only_own_client_content_for_clients(workspace, team, ella, viewer, manager, content):
    set_mode(workspace, SINGLE)
    other_org = Organization.objects.create(name="Other org")
    other_ws = Workspace.objects.create(organization=other_org, name="Other client", approval_workflow_mode=SINGLE)
    join(other_ws, team, "owner")
    create_manual_channel(other_ws, "instagram", "Other IG")
    foreign = create_content(
        other_ws,
        "Foreign reel",
        team,
        social_account_ids=other_ws.social_accounts.filter(jrc_channel__is_enabled=True).values_list("pk", flat=True),
    )
    to_review(foreign, team)
    to_client_review(content, team)

    html = board_html(ella)
    assert "Waiting for you" in html and "Ella garden reel" in html
    assert "Foreign reel" not in html.split("Waiting for you")[1].split("</section>")[0]
    assert "?tab=approval" in html
    # the team, a viewer and a client with nothing pending see no such list
    for person in (team, manager, viewer):
        assert "data-waiting-for-you" not in board_html(person)
    decide(ella, content, "approve")
    assert "data-waiting-for-you" not in board_html(ella)


def test_waiting_for_you_follows_the_two_stage_order(workspace, team, ella, content):
    set_mode(workspace, TWO_STAGE)
    to_review(content, team)
    assert "data-waiting-for-you" not in board_html(ella)
    decide(team, content, "approve")
    assert "data-waiting-for-you" in board_html(ella)
    decide(ella, content, "request_changes", comment="Needs work.")
    assert "data-waiting-for-you" not in board_html(ella)
