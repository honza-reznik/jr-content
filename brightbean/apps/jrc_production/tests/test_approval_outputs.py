"""P2-B49: approval per output in the Approval tab (JRC-89) and publishing without approval (JRC-78)."""

import uuid
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.api_keys.services import issue_api_key
from apps.approvals.models import ApprovalAction, PostComment
from apps.calendar.models import Queue
from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import StageChange
from apps.jrc_production.services import (
    add_content_channel,
    approve_all_outputs,
    content_membership,
    create_content,
    decide_output,
    mark_published_manually,
    move_content,
    pipeline_stage,
    set_publication_date,
)
from apps.jrc_texts import services as texts
from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_video.carousel import change_items
from apps.jrc_video.models import ContentItem, ImageVersion, VideoAccount, VideoAsset, VideoProject, VideoVersion
from apps.media_library.models import MediaAsset
from apps.members.models import (
    BUILTIN_ROLE_PERMISSIONS,
    CustomRole,
    OrgMembership,
    RolePermissionPolicy,
    WorkspaceMembership,
)
from apps.members.permissions import can_publish_directly, can_schedule, release_blocker
from apps.notifications.models import EventType, Notification
from apps.social_accounts.models import SocialAccount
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
    final = VideoVersion.objects.create(
        video=video, number=1, ff_version_id=uuid.uuid4(), status="ready", duration_s=20
    )
    video.final_version = final
    video.save(update_fields=["final_version"])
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
        item.final_image = images[item.name]
        item.save(update_fields=["final_image"])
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
        "final": final,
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


def rewrite_caption(post, output, user, caption):
    current = texts.latest_saved_captions([output.pk])[output.pk]
    texts.save_caption(post.pk, output.pk, user, caption, base_version_id=current.pk)


def decision_form(browser, post, output, decision="approve"):
    panel = browser.get(detail(post, output)).context["approval_panel"]
    return {
        "decision": decision,
        "platform_post": output.pk,
        "expected_status": panel["output"].status,
        "expected_revision": panel["revision"] or "",
    }


def bulk_form(browser, post):
    waiting = browser.get(detail(post)).context["approval_waiting"]
    return {"decision": "approve_all", "output": [f"{entry['output'].pk}:{entry['revision']}" for entry in waiting]}


def decide_as(post, output, user, decision="approve", **kwargs):
    form = decision_form(login(user), post, output, decision)
    return decide_output(
        post,
        output.pk,
        user,
        decision,
        expected_status=form["expected_status"],
        expected_revision=form["expected_revision"],
        **kwargs,
    )


# ---- AK1: what goes out, per output -----------------------------------------------------------------


@pytest.mark.parametrize("platform, visible", [("facebook", (0, 1, 2)), ("youtube", (1,))])
def test_approval_uses_the_automatic_publisher_media_for_a_rest_post(workspace, user, platform, visible):
    OrgMembership.objects.update_or_create(
        user=user, organization=workspace.organization, defaults={"org_role": "owner"}
    )
    account = SocialAccount.objects.create(
        workspace=workspace, platform=platform, account_platform_id="test-account", account_name="Test channel"
    )
    assets = [
        MediaAsset.objects.create(workspace=workspace, filename=name, file=file, media_type=kind)
        for name, file, kind in [
            ("first.jpg", "test/first.jpg", "image"),
            ("second.mp4", "test/second.mp4", "video"),
            ("third.jpg", "test/third.jpg", "image"),
            ("missing.jpg", "", "image"),
        ]
    ]
    key = issue_api_key(
        workspace=workspace,
        social_accounts=[account],
        issued_by=user,
        name="Approval test",
        permissions=["create_posts"],
    )
    response = Client(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}").post(
        "/api/v1/posts/",
        {
            "social_account_id": str(account.pk),
            "caption": "Caption for the publisher",
            "action": "draft",
            "media_asset_ids": [str(asset.pk) for asset in assets],
        },
        content_type="application/json",
        secure=True,
    )
    assert response.status_code == 201, response.content
    post = Post.objects.get(pk=response.json()["id"])
    output = post.platform_posts.get()
    if platform == "youtube":
        output.platform_extra = {"thumbnail_asset_id": str(assets[0].pk)}
        output.save(update_fields=["platform_extra"])
    set_mode(workspace, SINGLE)
    to_review(post, user)
    page = login(user).get(detail(post, output))
    panel = page.context["approval_panel"]
    assert [row.media_asset_id for row in panel["attachments"]] == [assets[index].pk for index in visible]
    html = page.content.decode()
    assert "Caption for the publisher" in html
    assert "caption only" not in html
    for index in visible:
        assert f'data-approval-attachment="{assets[index].pk}"' in html
    if platform == "youtube":
        assert 'data-approval-artwork="thumbnail_file"' in html


def test_each_output_shows_what_goes_out_and_not_the_script(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    VideoAccount.objects.create(user=user, ff_user_id=uuid.uuid4(), synced_at=timezone.now())

    reel = login(user).get(detail(post, three["reel"])).content.decode()
    assert "SECRET SCRIPT LINE" not in reel
    assert "Reel caption #garden" in reel and "Story caption" not in reel
    # Publication and Approval use the same final video. The later ready version is previewed separately.
    path = f"/projects/{three['project'].ff_project_id}/assets/{three['video'].ff_asset_id}"
    final_path = f"{path}?embed=1&amp;version={three['final'].ff_version_id}"
    assert f'data-player="{final_path}"' in reel
    assert f'data-latest-player="{path}?embed=1&amp;version={three["latest"].ff_version_id}"' in reel
    assert 'data-final-number="1"' in reel and 'data-latest-number="2"' in reel and 'data-latest-number="3"' not in reel
    publish_reel = login(user).get(detail(post, three["reel"], tab="publish")).content.decode()
    assert f'data-publish-preview="{final_path}"' in publish_reel
    assert "data-approval-thumbnail" in reel and "Thumbnail · version 1" in reel
    # Output tabs name every output and its state; only one output is shown at a time.
    assert reel.count("data-output-link=") == 3 and reel.count('data-output-mark="waiting"') == 3

    final_image = three["images"]["Roses"]
    latest_image = ImageVersion.objects.create(
        item=final_image.item,
        number=2,
        image="jrc/images/roses-latest.jpg",
        uploaded_by=user,
        original_name="roses-latest.jpg",
        content_type="image/jpeg",
        size=100,
        width=1080,
        height=1920,
    )
    # Approval and Publish use small previews. Content uses the larger image.
    image_url = reverse("jrc_video:image_file", args=[workspace.pk, post.pk, final_image.pk]) + "?preview=small"
    latest_url = reverse("jrc_video:image_file", args=[workspace.pk, post.pk, latest_image.pk]) + "?preview=small"
    story = login(user).get(detail(post, three["story"])).content.decode()
    publish_story = login(user).get(detail(post, three["story"], tab="publish")).content.decode()
    assert f'data-image="{image_url}"' in story and f'src="{image_url}"' in publish_story
    assert f'data-latest-image="{latest_url}"' in story
    assert story.index("1 · Roses") < story.index("2 · Basil")
    assert f"/versions/{three['images']['Roses'].pk}/" in story or str(three["images"]["Roses"].pk) in story
    assert "Story caption" in story and "data-approval-thumbnail" not in story

    text_only = login(user).get(detail(post, three["text"])).content.decode()
    assert "This output goes out with its caption only." in text_only and "Only words here" in text_only


def test_approval_opens_on_the_first_output_waiting_for_the_member(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    decide_as(post, three["reel"], user)  # now pending_client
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
        decision_form(login(user), post, three["reel"]),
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
    login(user).post(decide_url(post), bulk_form(login(user), post))
    Notification.objects.all().delete()

    browser = login(ella)
    form = decision_form(browser, post, three["story"], "request_changes")
    empty = browser.post(decide_url(post), {**form, "comment": "  "}, follow=True)
    assert "Tell the team what to change" in empty.content.decode()
    assert statuses(post)[three["story"].pk] == "pending_client"

    browser.post(decide_url(post), {**form, "comment": "Swap Basil for the dahlia photo."})
    now = statuses(post)
    assert now[three["story"].pk] == "changes_requested"
    assert now[three["reel"].pk] == now[three["text"].pk] == "pending_client"
    comment = PostComment.objects.get(post=post)
    assert comment.body == f"{three['story'].output_title}: Swap Basil for the dahlia photo."
    assert comment.visibility == "external"
    # The same notification as today's change request: the author hears about it.
    assert Notification.objects.filter(user=user, event_type=EventType.POST_CHANGES_REQUESTED).count() == 1


@pytest.mark.parametrize("may_approve", [True, False])
def test_approval_tab_respects_separate_decision_grants(workspace, user, ella, three, may_approve):
    set_mode(workspace, TWO_STAGE)
    post, output = three["post"], three["story"]
    to_review(post, user)
    team = login(user)
    team.post(decide_url(post), bulk_form(team, post))
    RolePermissionPolicy.objects.create(
        organization=workspace.organization,
        overrides={"client": {"approve_posts": may_approve, "request_changes": not may_approve}},
    )
    browser = login(ella)
    panel = browser.get(detail(post, output)).context["approval_panel"]
    assert panel["can_approve"] is may_approve
    assert panel["can_request_changes"] is not may_approve
    assert panel["revision"]

    form = decision_form(browser, post, output, "request_changes")
    response = browser.post(decide_url(post), {**form, "comment": "Swap the photos."})
    assert response.status_code == (403 if may_approve else 302)
    assert statuses(post)[output.pk] == ("pending_client" if may_approve else "changes_requested")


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
        bulk_form(login(user), post),
    )
    assert set(statuses(post).values()) == {"pending_client"}
    Notification.objects.all().delete()

    client_page = login(ella).get(detail(post)).content.decode()
    assert "Approve all (3)" in client_page
    response = login(ella).post(
        decide_url(post),
        bulk_form(login(ella), post),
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
    seen = dict(value.split(":", 1) for value in bulk_form(login(user), post)["output"][:-1])
    with pytest.raises(ValidationError, match="changed"):
        approve_all_outputs(post, user, expected=seen)
    assert set(statuses(post).values()) == {"pending_review"}


def test_stale_output_decision_is_refused(workspace, user, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    form = decision_form(login(user), post, three["reel"])
    decide_as(post, three["reel"], user)
    with pytest.raises(ValidationError, match="changed"):
        decide_output(
            post,
            three["reel"].pk,
            user,
            "approve",
            expected_status=form["expected_status"],
            expected_revision=form["expected_revision"],
        )
    with pytest.raises(ValidationError):
        decide_output(post, uuid.uuid4(), user, "approve", expected_status="pending_review", expected_revision="")


@pytest.mark.parametrize("bulk", [False, True])
def test_approval_refuses_a_changed_caption_at_the_same_step(workspace, user, three, bulk):
    set_mode(workspace, SINGLE)
    post = three["post"]
    output = three["text"]
    to_review(post, user)
    browser = login(user)
    form = bulk_form(browser, post) if bulk else decision_form(browser, post, output)
    rewrite_caption(post, output, user, "Caption changed during review.")
    assert statuses(post)[output.pk] == "pending_review"

    response = browser.post(decide_url(post), form, follow=True)
    assert b"Refresh the page and try again." in response.content
    assert set(statuses(post).values()) == {"pending_review"}
    assert not ApprovalAction.objects.filter(post=post, action="approved").exists()

    fresh_form = bulk_form(browser, post) if bulk else decision_form(browser, post, output)
    browser.post(decide_url(post), fresh_form)
    assert statuses(post)[output.pk] == "approved"


def test_approval_refuses_a_reordered_carousel_at_the_same_step(workspace, user, three):
    set_mode(workspace, SINGLE)
    post, output = three["post"], three["story"]
    to_review(post, user)
    browser = login(user)
    form = decision_form(browser, post, output)
    order = [str(pk) for pk in output.content_items.values_list("pk", flat=True)]
    change_items(post, output, user, order=order[::-1])
    assert statuses(post)[output.pk] == "pending_review"

    response = browser.post(decide_url(post), form, follow=True)
    assert b"Refresh the page and try again." in response.content
    assert statuses(post)[output.pk] == "pending_review"


@pytest.mark.parametrize(
    ("decision", "with_output"),
    [("approve", False), ("request_changes", False), ("approve_all", False), ("approve", True)],
)
def test_legacy_approval_form_requires_a_refresh(workspace, user, three, decision, with_output):
    set_mode(workspace, SINGLE)
    post, output = three["post"], three["reel"]
    to_review(post, user)
    rewrite_caption(post, output, user, "A new caption while the old form is open.")
    browser = login(user)
    legacy = {"decision": decision, "expected_stage": "review", "comment": "Change it."}
    if with_output:
        legacy.update(platform_post=output.pk, expected_status="pending_review")
    response = browser.post(decide_url(post), legacy, follow=True)
    assert b"Refresh the Approval tab" in response.content
    assert statuses(post)[output.pk] == "pending_review"
    assert not ApprovalAction.objects.filter(post=post, action__in=["approved", "changes_requested"]).exists()


def test_review_includes_outputs_of_a_disabled_channel(workspace, user, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    to_review(post, user)
    browser = login(user)
    decide_as(post, three["reel"], user)
    channel = three["story"].social_account.jrc_channel
    channel.is_enabled = False
    channel.save(update_fields=["is_enabled"])
    page = browser.get(detail(post, three["story"]))
    assert b"Approve all (2)" in page.content and b"Story caption" in page.content
    browser.post(decide_url(post), decision_form(browser, post, three["story"]))
    assert statuses(post)[three["story"].pk] == "approved"
    browser.post(decide_url(post), bulk_form(browser, post))
    assert set(statuses(post).values()) == {"approved"}


def test_content_link_keeps_the_disabled_format_and_explains_how_to_submit(workspace, user, three):
    set_mode(workspace, SINGLE)
    post, story = three["post"], three["story"]
    channel = story.social_account.jrc_channel
    channel.is_enabled = False
    channel.save(update_fields=["is_enabled"])
    browser = login(user)

    page = browser.get(detail(post, story))
    panel = page.context["approval_panel"]
    assert panel["output"] == story and not panel["can_submit"]
    assert b"Enable the channel to open" in page.content
    assert b"Ready for approval" not in page.content

    content = browser.get(detail(post).split("?")[0] + panel["content_url"])
    assert content.context["selected_output"] == story
    assert content.context["unavailable_output"] == story
    assert [item["id"] for item in content.context["output_links"] if item["selected"]] == [story.pk]
    assert b"Enable the channel to open" in content.content
    assert b"Ready for approval" not in content.content
    form = {"decision": "resubmit", "platform_post": story.pk, "expected_status": "draft"}
    assert browser.post(decide_url(post), form).status_code == 403
    assert set(statuses(post).values()) == {"draft"}


def test_client_board_includes_content_with_a_mixed_review_state(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    decide_as(post, three["reel"], user)
    decide_as(post, three["story"], user)
    decide_as(post, three["story"], ella, "request_changes", comment="Use the other photo.")
    page = login(ella).get(reverse("jrc_production:board"))
    assert post in page.context["waiting_for_you"]


def test_editor_resubmits_only_the_returned_output_after_a_sibling_is_published(workspace, user, ella, editor, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    reel, story, text = three["reel"], three["story"], three["text"]
    to_review(post, user)
    decide_as(post, reel, user)
    decide_as(post, text, user)
    mark_published_manually(post, text.pk, ella)
    decide_as(post, story, user, "request_changes", comment="Rewrite the caption.")
    rewrite_caption(post, story, editor, "Rewritten caption.")

    form = {"decision": "resubmit", "platform_post": story.pk, "expected_status": "changes_requested"}
    assert login(ella).post(decide_url(post), form).status_code == 403
    browser = login(editor)
    assert b"Ready for approval" in browser.get(detail(post, story, tab="content")).content
    response = browser.post(decide_url(post), form, follow=True)
    assert b"to review." in response.content
    assert statuses(post) == {reel.pk: "approved", text.pk: "published", story.pk: "pending_review"}
    assert ApprovalAction.objects.filter(post=post, platform_post=story, action="resubmitted", user=editor).exists()


def test_editor_submits_a_draft_after_a_sibling_is_published(workspace, user, ella, editor, three):
    set_mode(workspace, SINGLE)
    post = three["post"]
    reel, story, published = three["reel"], three["story"], three["text"]
    mark_published_manually(post, published.pk, ella)
    form = {"decision": "resubmit", "platform_post": story.pk, "expected_status": "draft"}
    assert login(ella).post(decide_url(post), form).status_code == 403
    browser = login(editor)
    assert b"Ready for approval" in browser.get(detail(post, story, tab="content")).content
    assert browser.post(decide_url(post), form).status_code == 302
    assert statuses(post) == {reel.pk: "draft", story.pk: "pending_review", published.pk: "published"}
    assert ApprovalAction.objects.filter(post=post, platform_post=story, action="submitted", user=editor).exists()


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
    decide_as(post, three["reel"], user)
    # The team cannot request changes at the client's step; the client can.
    with pytest.raises(PermissionDenied):
        decide_as(post, three["reel"], user, "request_changes", comment="x")
    decide_as(post, three["reel"], ella)
    assert statuses(post)[three["reel"].pk] == "approved"


def test_organization_admin_approves_an_output_on_behalf_of_the_client(workspace, organization, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    decide_as(post, three["reel"], user)
    admin = make_user("admin-b49@example.test", "Ada Admin")
    OrgMembership.objects.create(organization=organization, user=admin, org_role="admin")
    page = login(admin).get(detail(post, three["reel"])).content.decode()
    assert "Approve on behalf of the client" in page and "Request changes</button>" not in page
    response = login(admin).post(
        decide_url(post),
        decision_form(login(admin), post, three["reel"]),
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


@pytest.mark.parametrize("role", ["client", "manager", "owner", "admin"])
def test_client_and_team_publish_a_draft_without_approval(workspace, user, three, role):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    person = make_user(f"publisher-{role}@example.test", role.title())
    if role == "admin":
        OrgMembership.objects.create(organization=workspace.organization, user=person, org_role="admin")
    else:
        join(workspace, person, role)
    membership = content_membership(workspace, person)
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
    assert "Mark as published" in page and "Confirm scheduled manually" in page
    assert "It needs approval" not in page


@pytest.mark.parametrize("grant", [False, True])
def test_custom_client_role_needs_effective_grant_to_bypass_approval(workspace, ella, three, grant):
    set_mode(workspace, TWO_STAGE)
    custom = CustomRole.objects.create(
        organization=workspace.organization, name="Custom client", permissions={"publish_directly": grant}
    )
    membership = WorkspaceMembership.objects.get(workspace=workspace, user=ella)
    membership.custom_role = custom
    membership.save(update_fields=["custom_role"])
    assert bool(release_blocker(workspace, "draft", membership)) is not grant
    post = three["post"]
    if grant:
        assert mark_published_manually(post, three["text"].pk, ella).platform_post_id == three["text"].pk
    else:
        with pytest.raises(ValidationError, match="approval"):
            mark_published_manually(post, three["text"].pk, ella)


def test_client_can_set_output_date_but_cannot_delete_channel_queue(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post, output = three["post"], three["text"]
    queue = Queue.objects.create(workspace=workspace, social_account=output.social_account, name="Weekly")
    browser = login(ella)
    page = browser.get(detail(post, output, "publish"))
    assert b"Confirm scheduled manually" in page.content
    when = timezone.now() + timedelta(days=1)
    response = browser.post(
        detail(post, output, "publish"),
        {"action": "set_date", "platform_post": output.pk, "scheduled_at": when.strftime("%Y-%m-%dT%H:%M")},
    )
    assert response.status_code == 302
    assert statuses(post)[output.pk] == "scheduled"

    queue_url = reverse("calendar:queue_delete", args=[workspace.pk, queue.pk])
    queues_url = reverse("calendar:queue_list", args=[workspace.pk])
    assert b"Create Queue" not in browser.get(queues_url).content
    assert browser.post(queue_url).status_code == 403
    assert Queue.objects.filter(pk=queue.pk).exists()
    team = login(user)
    assert b"Create Queue" in team.get(queues_url).content
    assert team.post(queue_url).status_code == 302
    assert not Queue.objects.filter(pk=queue.pk).exists()


def test_output_in_review_still_waits_for_its_decision(workspace, user, ella, three):
    set_mode(workspace, TWO_STAGE)
    post = three["post"]
    to_review(post, user)
    with pytest.raises(ValidationError, match="waiting for a review decision"):
        mark_published_manually(post, three["text"].pk, ella)
