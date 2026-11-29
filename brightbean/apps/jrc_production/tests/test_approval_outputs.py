"""P2-B49: approval per output in the Approval tab (JRC-89) and publishing without approval (JRC-78)."""

import uuid
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import ApprovalAction, PostComment
from apps.composer.models import PlatformPost
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import StageChange
from apps.jrc_production.services import (
    add_content_channel,
    approve_all_outputs,
    create_content,
    decide_output,
    mark_published_manually,
    move_content,
    pipeline_stage,
    set_publication_date,
)
from apps.jrc_texts import services as texts
from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_video.models import ContentItem, ImageVersion, VideoAccount, VideoAsset, VideoProject, VideoVersion
from apps.members.models import BUILTIN_ROLE_PERMISSIONS, OrgMembership, WorkspaceMembership
from apps.members.permissions import can_publish_directly, can_schedule, release_blocker
from apps.notifications.models import EventType, Notification
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db

SINGLE = "required_internal"
TWO_STAGE = "required_internal_and_client"


def make_user(email, name):
    return User.objects.create_user(email=email, password="testpass123", name=name, tos_accepted_at=timezone.now())


def join(workspace, user, role):
    return WorkspaceMembership.objects.update_or_create(
        workspace=workspace, user=user, defaults={"workspace_role": role}
    )[0]


def set_mode(workspace, mode):
    Workspace.objects.filter(pk=workspace.pk).update(approval_workflow_mode=mode)
    workspace.refresh_from_db()


def login(user):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def ella(workspace):
    person = make_user("ella-b49@example.test", "Ella")
    join(workspace, person, "client")
    return person


@pytest.fixture
def editor(workspace):
    person = make_user("editor-b49@example.test", "Eda Editor")
    join(workspace, person, "editor")
    return person


@pytest.fixture
def three(workspace, user):
    """One content with three outputs: a Reel with a video, a Story carousel and an Instagram Post with a caption only."""
    instagram = create_manual_channel(workspace, "instagram", "Ella Instagram")
    post = create_content(workspace, "Garden in November", user, social_account_ids=[instagram.pk])
    reel = post.platform_posts.get()
    PlatformPost.objects.filter(pk=reel.pk).update(output_format="short_form")
    story = add_content_channel(post, instagram.pk, user, "story")
    text_only = add_content_channel(post, instagram.pk, user, "post")
    reel.refresh_from_db()

    project = VideoProject.objects.create(workspace=workspace, ff_project_id=uuid.uuid4(), synced_at=timezone.now())
    video = VideoAsset.objects.create(platform_post=reel, ff_asset_id=uuid.uuid4())
    VideoVersion.objects.create(video=video, number=1, ff_version_id=uuid.uuid4(), status="ready", duration_s=20)
    latest = VideoVersion.objects.create(video=video, number=2, ff_version_id=uuid.uuid4(), status="ready")
    VideoVersion.objects.create(video=video, number=3, ff_version_id=uuid.uuid4(), status="processing")

    first = ContentItem.objects.create(platform_post=story, kind="image", position=1, name="Roses")
    second = ContentItem.objects.create(platform_post=story, kind="image", position=2, name="Basil")
    images = {}
    for item in (first, second):
        images[item.name] = ImageVersion.objects.create(
            item=item,
            number=1,
            image=f"jrc/images/{item.pk}.jpg",
            original_name=f"{item.name}.jpg",
            content_type="image/jpeg",
            size=100,
            width=1080,
            height=1920,
            uploaded_by=user,
        )
    ChannelThumbnail.objects.create(
        post=post,
        platform_post=reel,
        number=1,
        image="jrc/thumbs/reel.jpg",
        original_name="reel.jpg",
        content_type="image/jpeg",
        size=100,
        width=1280,
        height=720,
        uploaded_by=user,
    )
    for output, caption in ((reel, "Reel caption #garden"), (story, "Story caption"), (text_only, "Only words here")):
        texts.save_caption(post.pk, output.pk, user, caption)
    script = texts.create_document(post.pk, user, markdown="SECRET SCRIPT LINE")
    assert script
    return {
        "post": post,
        "reel": reel,
        "story": story,
        "text": text_only,
        "project": project,
        "video": video,
        "latest": latest,
        "images": images,
    }


def to_review(post, user):
    return move_content(post, "review", user, expected_stage=pipeline_stage(post))


def detail(post, output=None, tab="approval"):
    url = reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})
    return url + f"?tab={tab}" + (f"&output={output.pk}" if output else "")


def decide_url(post):
    return reverse("jrc_production:approval_decision", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


def statuses(post):
    return dict(post.platform_posts.values_list("pk", "status"))


# ---- AK1: what goes out, per output -----------------------------------------------------------------


def test_each_output_shows_what_goes_out_and_not_the_script(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    VideoAccount.objects.create(user=user, ff_user_id=uuid.uuid4(), synced_at=timezone.now())

    reel = login(user).get(detail(post, three["reel"])).content.decode()
    assert "SECRET SCRIPT LINE" not in reel
    assert "Reel caption #garden" in reel and "Story caption" not in reel
    # The latest finished version plays in the FreeFrame player (comments included), not the converting v3.
    path = f"/projects/{three['project'].ff_project_id}/assets/{three['video'].ff_asset_id}"
    assert f'data-player="{path}?embed=1&amp;version={three["latest"].ff_version_id}"' in reel
    assert "· v2" in reel and "· v3" not in reel
    assert "data-approval-thumbnail" in reel and "Thumbnail · version 1" in reel
    # Output tabs name every output and its state; only one output is shown at a time.
    assert reel.count("data-output-link=") == 3 and reel.count('data-output-mark="waiting"') == 3

    story = login(user).get(detail(post, three["story"])).content.decode()
    assert story.index("1 · Roses") < story.index("2 · Basil")
    assert f"/versions/{three['images']['Roses'].pk}/" in story or str(three["images"]["Roses"].pk) in story
    assert "Story caption" in story and "data-approval-thumbnail" not in story

    text_only = login(user).get(detail(post, three["text"])).content.decode()
    assert "This output goes out with its caption only." in text_only and "Only words here" in text_only


def test_approval_opens_on_the_first_output_waiting_for_the_member(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    decide_output(post, three["reel"].pk, user, "approve", expected_status="pending_review")  # now pending_client
    page = login(ella).get(detail(post)).content.decode()
    assert f'data-approval-output="{three["reel"].pk}"' in page
    # The team opens on an output still waiting for the team.
    team = login(user).get(detail(post)).content.decode()
    assert f'data-approval-output="{three["story"].pk}"' in team


# ---- AK2: approve one, request changes, approve all -------------------------------------------------


def test_approve_one_output_changes_only_that_output(workspace, user, ella, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    response = login(user).post(
        decide_url(post),
        {"decision": "approve", "platform_post": three["reel"].pk, "expected_status": "pending_review"},
        follow=True,
    )
    assert response.status_code == 200
    assert "Approved: Instagram" in response.content.decode()
    now = statuses(post)
    assert now[three["reel"].pk] == "approved"
    assert now[three["story"].pk] == now[three["text"].pk] == "pending_review"
    action = ApprovalAction.objects.get(post=post, action="approved")
    assert action.platform_post_id == three["reel"].pk
    history = login(user).get(detail(post, tab="history")).content.decode()
    assert f"Approved · {three['reel'].output_title}" in history
    # The detail redirects back to the decided output; the header stays in Review until all are decided.
    assert pipeline_stage(post) == "review"


def test_request_changes_on_one_output_needs_a_comment_and_names_it(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    approve_all_outputs(post, user, expected={str(pk): "pending_review" for pk in statuses(post)})
    Notification.objects.all().delete()

    empty = login(ella).post(
        decide_url(post),
        {
            "decision": "request_changes",
            "platform_post": three["story"].pk,
            "expected_status": "pending_client",
            "comment": "  ",
        },
        follow=True,
    )
    assert "Tell the team what to change" in empty.content.decode()
    assert statuses(post)[three["story"].pk] == "pending_client"

    login(ella).post(
        decide_url(post),
        {
            "decision": "request_changes",
            "platform_post": three["story"].pk,
            "expected_status": "pending_client",
            "comment": "Swap Basil for the dahlia photo.",
        },
    )
    now = statuses(post)
    assert now[three["story"].pk] == "changes_requested"
    assert now[three["reel"].pk] == now[three["text"].pk] == "pending_client"
    comment = PostComment.objects.get(post=post)
    assert comment.body == f"{three['story'].output_title}: Swap Basil for the dahlia photo."
    assert comment.visibility == "external"
    # The same notification as today's change request: the author hears about it.
    assert Notification.objects.filter(user=user, event_type=EventType.POST_CHANGES_REQUESTED).count() == 1


def test_approve_all_approves_every_waiting_output_once(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    author = make_user("author-b49@example.test", "Ann Author")
    join(workspace, author, "manager")
    post.author = author
    post.save(update_fields=["author"])

    page = login(user).get(detail(post)).content.decode()
    assert "Approve all (3)" in page and 'data-jrc-confirm="Approve all 3 outputs waiting for your approval:' in page
    login(user).post(
        decide_url(post),
        {"decision": "approve_all", "output": [f"{pk}:pending_review" for pk in statuses(post)]},
    )
    assert set(statuses(post).values()) == {"pending_client"}
    Notification.objects.all().delete()

    client_page = login(ella).get(detail(post)).content.decode()
    assert "Approve all (3)" in client_page
    response = login(ella).post(
        decide_url(post),
        {"decision": "approve_all", "output": [f"{pk}:pending_client" for pk in statuses(post)]},
        follow=True,
    )
    assert "Approved 3 outputs." in response.content.decode()
    assert set(statuses(post).values()) == {"approved"}
    assert pipeline_stage(post) == "approved"
    assert StageChange.objects.filter(post=post, to_stage="approved", user=ella).exists()
    # Recorded per output, announced once to the author.
    assert ApprovalAction.objects.filter(post=post, action="approved", user=ella).count() == 3
    assert Notification.objects.filter(user=author, event_type=EventType.POST_APPROVED).count() == 1
    assert "Approve all" not in login(ella).get(detail(post)).content.decode()


def test_approve_all_refuses_when_the_waiting_outputs_changed(workspace, user, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    seen = {str(three["reel"].pk): "pending_review", str(three["story"].pk): "pending_review"}
    with pytest.raises(ValidationError, match="changed"):
        approve_all_outputs(post, user, expected=seen)
    assert set(statuses(post).values()) == {"pending_review"}


def test_stale_output_decision_is_refused(workspace, user, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    decide_output(post, three["reel"].pk, user, "approve", expected_status="pending_review")
    with pytest.raises(ValidationError, match="changed"):
        decide_output(post, three["reel"].pk, user, "approve", expected_status="pending_review")
    with pytest.raises(ValidationError):
        decide_output(post, uuid.uuid4(), user, "approve", expected_status="pending_review")


# ---- AK2: the same permissions as today --------------------------------------------------------------


@pytest.mark.parametrize("role", ["viewer", "editor", "contributor"])
def test_roles_without_approval_cannot_decide_an_output(workspace, user, three, role):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    person = make_user(f"{role}-b49@example.test", role.title())
    join(workspace, person, role)
    page = login(person).get(detail(post)).content.decode()
    assert "Your decision" not in page and "Approve all" not in page
    for body in (
        {"decision": "approve", "platform_post": three["reel"].pk, "expected_status": "pending_review"},
        {
            "decision": "request_changes",
            "platform_post": three["reel"].pk,
            "expected_status": "pending_review",
            "comment": "x",
        },
        {"decision": "approve_all", "output": [f"{pk}:pending_review" for pk in statuses(post)]},
    ):
        assert login(person).post(decide_url(post), body).status_code == 403
    assert set(statuses(post).values()) == {"pending_review"}


def test_client_decides_only_its_own_step(workspace, user, ella, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    assert "Your decision" not in login(ella).get(detail(post)).content.decode()
    body = {"decision": "approve", "platform_post": three["reel"].pk, "expected_status": "pending_review"}
    assert login(ella).post(decide_url(post), body).status_code == 403

    set_mode(workspace, TWO_STAGE)
    assert login(ella).post(decide_url(post), body).status_code == 403  # the team checks first
    decide_output(post, three["reel"].pk, user, "approve", expected_status="pending_review")
    # The team cannot request changes at the client's step; the client can.
    with pytest.raises(PermissionDenied):
        decide_output(post, three["reel"].pk, user, "request_changes", expected_status="pending_client", comment="x")
    decide_output(post, three["reel"].pk, ella, "approve", expected_status="pending_client")
    assert statuses(post)[three["reel"].pk] == "approved"


def test_organization_admin_approves_an_output_on_behalf_of_the_client(workspace, organization, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    decide_output(post, three["reel"].pk, user, "approve", expected_status="pending_review")
    admin = make_user("admin-b49@example.test", "Ada Admin")
    OrgMembership.objects.create(organization=organization, user=admin, org_role="admin")
    page = login(admin).get(detail(post, three["reel"])).content.decode()
    assert "Approve on behalf of the client" in page and "Request changes</button>" not in page
    response = login(admin).post(
        decide_url(post),
        {"decision": "approve", "platform_post": three["reel"].pk, "expected_status": "pending_client"},
        follow=True,
    )
    assert "Approved on behalf of the client: " in response.content.decode()
    action = ApprovalAction.objects.filter(post=post, platform_post=three["reel"], user=admin).get()
    assert action.on_behalf_of_client


def test_other_clients_member_cannot_decide_an_output(workspace, organization, user, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    other = Workspace.objects.create(organization=organization, name="Other client")
    stranger = make_user("stranger-b49@example.test", "Stranger")
    join(other, stranger, "client")
    body = {"decision": "approve", "platform_post": three["reel"].pk, "expected_status": "pending_review"}
    assert login(stranger).post(decide_url(post), body).status_code == 404
    assert set(statuses(post).values()) == {"pending_review"}


# ---- AK3: client and admin publish without approval ---------------------------------------------------


def test_publish_directly_belongs_to_owner_manager_and_client_only():
    holders = {role for role, grants in BUILTIN_ROLE_PERMISSIONS.items() if grants.get("publish_directly")}
    assert holders == {"owner", "manager", "client"}


@pytest.mark.parametrize("role", ["client", "manager", "owner"])
def test_client_and_team_publish_a_draft_without_approval(workspace, user, three, role):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    person = make_user(f"publisher-{role}@example.test", role.title())
    membership = join(workspace, person, role)
    assert can_schedule(membership) and can_publish_directly(membership)
    assert release_blocker(workspace, "draft", membership) == ""
    assert release_blocker(workspace, "draft") != ""  # nobody acting: the mode still asks for approval
    text_only = three["text"]
    publication = mark_published_manually(post, text_only.pk, person)
    assert publication.platform_post_id == text_only.pk
    when = timezone.now() + timedelta(days=2)
    planned = set_publication_date(post, three["story"].pk, person, when)
    assert planned.status == "scheduled"


@pytest.mark.parametrize("role", ["editor", "contributor", "viewer"])
def test_other_roles_still_cannot_publish(workspace, user, three, role):
    set_mode(workspace, SINGLE)
    person = make_user(f"nopublish-{role}@example.test", role.title())
    membership = join(workspace, person, role)
    assert not can_schedule(membership) and not can_publish_directly(membership)
    assert release_blocker(workspace, "draft", membership) != ""
    with pytest.raises(PermissionDenied):
        mark_published_manually(three["post"], three["text"].pk, person)
    with pytest.raises(PermissionDenied):
        set_publication_date(three["post"], three["text"].pk, person, timezone.now() + timedelta(days=1))


def test_client_sees_publish_actions_on_a_draft_in_a_mode_with_approval(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    page = login(ella).get(detail(post, three["text"], tab="publish")).content.decode()
    assert "Mark as published" in page and "Set date" in page
    assert "It needs approval" not in page


def test_output_in_review_still_waits_for_its_decision(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    with pytest.raises(ValidationError, match="waiting for a review decision"):
        mark_published_manually(post, three["text"].pk, ella)
