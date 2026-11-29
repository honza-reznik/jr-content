import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import ApprovalAction, PostComment
from apps.approvals.services import _record_action
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import StageChange
from apps.jrc_production.services import create_content
from apps.members.models import WorkspaceMembership

pytestmark = pytest.mark.django_db


@pytest.fixture
def content_with_history(workspace, user):
    create_manual_channel(workspace, "instagram", "Ella Instagram")
    post = create_content(
        workspace,
        "Ella garden reel",
        user,
        social_account_ids=workspace.social_accounts.filter(jrc_channel__is_enabled=True).values_list("pk", flat=True),
    )
    post.caption = "A short story about the garden."
    post.internal_notes = "Team only: confirm the location release."
    post.save(update_fields=["caption", "internal_notes", "updated_at"])
    StageChange.objects.create(
        post=post, from_stage="idea", to_stage="script", user=user, note="Team only: validate the outline."
    )
    ApprovalAction.objects.create(
        post=post,
        user=user,
        action=ApprovalAction.ActionType.SUBMITTED,
        comment="Team only: internal approval feedback.",
    )
    PostComment.objects.create(
        post=post,
        author=user,
        body="Team only: internal discussion comment.",
        visibility=PostComment.Visibility.INTERNAL,
    )
    return post


def _detail_url(workspace, post, tab="script"):
    return (
        reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.id, "post_id": post.id})
        + f"?tab={tab}"
    )


@pytest.mark.parametrize(
    ("name", "email", "author_label"),
    [
        ("Alex Morgan", "a" * 64 + "@example.invalid", "Alex Morgan"),
        ("", "a" * 64 + "@example.invalid", "Unknown author"),
        ("  ", "A" * 64 + "@example.invalid", "Unknown author"),
        ("", "alex@example.invalid", "alex"),
    ],
)
def test_content_detail_author_uses_name_or_readable_fallback(client, workspace, org_owner, name, email, author_label):
    author = User.objects.create_user(email=email, name=name)
    post = create_content(workspace, "Older content", org_owner)
    post.author = author
    post.save(update_fields=["author"])
    comment = PostComment.objects.create(post=post, author=author, body="Original comment")
    PostComment.objects.create(post=post, author=author, parent_comment=comment, body="Reply")
    StageChange.objects.create(post=post, from_stage="idea", to_stage="script", user=author)
    client.force_login(org_owner)

    assert author.display_name == author_label
    for url, closing_tag in (
        (_detail_url(workspace, post), "p"),
        (reverse("jrc_production:overview_content", args=[post.pk]), "dd"),
    ):
        response = client.get(url)
        assert response.status_code == 200
        html = response.content.decode()
        assert f" by {author_label}</{closing_tag}>" in html
        assert "a" * 64 not in html.lower()
        if closing_tag == "dd":
            assert html.count(f'<span class="ovc-sub">{author_label} ·') == 2
            assert f'<span class="ovc-sub">{author_label}</span>' in html


def test_workspace_admin_can_view_content_tabs_and_combined_history(client, workspace, user, content_with_history):
    post = content_with_history
    WorkspaceMembership.objects.filter(user=user, workspace=workspace).update(workspace_role="manager")
    client.force_login(user)

    response = client.get(_detail_url(workspace, post, "history"))

    assert response.status_code == 200
    assert b"Script" in response.content
    assert b"video" in response.content
    assert b"caption" in response.content
    assert b"approval" in response.content
    assert b"history" in response.content
    assert b"Moved from Idea to Script" in response.content
    assert b"Submitted" in response.content
    assert b"Team only: internal approval feedback." in response.content
    assert b"Team only: confirm the location release." in response.content
    assert b"Team only: validate the outline." in response.content
    assert b"Team only: internal discussion comment." not in response.content


def test_client_can_view_content_but_not_team_notes(client, workspace, content_with_history):
    post = content_with_history
    client_user = User.objects.create_user(
        email="ella@example.test", password="testpass123", name="Ella", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=client_user, workspace=workspace, workspace_role="client")
    _record_action(
        post=post,
        platform_post=None,
        user=client_user,
        action=ApprovalAction.ActionType.CHANGES_REQUESTED,
        comment="Please adjust the opening shot.",
    )
    client.force_login(client_user)

    response = client.get(_detail_url(workspace, post, "history"))

    assert response.status_code == 200
    assert b"Ella garden reel" in response.content
    assert b"Team only: confirm the location release." not in response.content
    assert b"Team only: validate the outline." not in response.content
    assert b"Team only: internal approval feedback." not in response.content
    assert b"Team only: internal discussion comment." not in response.content
    assert b"Please adjust the opening shot." in response.content


def test_nonmember_cannot_view_content(client, workspace, user, content_with_history):
    WorkspaceMembership.objects.filter(user=user, workspace=workspace).delete()
    client.force_login(user)

    response = client.get(_detail_url(workspace, content_with_history))

    assert response.status_code == 404


def test_team_can_comment_reply_and_resolve(client, workspace, user, content_with_history):
    post = content_with_history
    WorkspaceMembership.objects.filter(user=user, workspace=workspace).update(workspace_role="manager")
    client.force_login(user)

    response = client.post(
        reverse("jrc_production:add_content_comment", kwargs={"workspace_id": workspace.id, "post_id": post.id}),
        {"body": "Team discussion"},
    )

    assert response.status_code == 302
    comment = PostComment.objects.get(post=post, body="Team discussion")
    assert comment.visibility == PostComment.Visibility.INTERNAL
    reply_response = client.post(
        reverse(
            "jrc_production:reply_to_content_comment",
            kwargs={"workspace_id": workspace.id, "post_id": post.id, "comment_id": comment.id},
        ),
        {"body": "Team follow-up"},
    )
    assert reply_response.status_code == 302
    reply = PostComment.objects.get(parent_comment=comment)
    assert reply.visibility == PostComment.Visibility.INTERNAL

    resolve_response = client.post(
        reverse(
            "jrc_production:resolve_content_comment",
            kwargs={"workspace_id": workspace.id, "post_id": post.id, "comment_id": comment.id},
        ),
        {"resolved": "true"},
    )
    assert resolve_response.status_code == 302
    comment.refresh_from_db()
    assert comment.is_resolved is True


def test_client_can_comment_but_cannot_see_or_resolve_internal_threads(client, workspace, user, content_with_history):
    post = content_with_history
    client_user = User.objects.create_user(
        email="ella@example.test", password="testpass123", name="Ella", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=client_user, workspace=workspace, workspace_role="client")
    internal = PostComment.objects.create(
        post=post, author=user, body="Private team note", visibility=PostComment.Visibility.INTERNAL
    )
    client.force_login(client_user)

    response = client.post(
        reverse("jrc_production:add_content_comment", kwargs={"workspace_id": workspace.id, "post_id": post.id}),
        {"body": "Client feedback", "visibility": "internal"},
    )
    assert response.status_code == 302
    client_comment = PostComment.objects.get(post=post, body="Client feedback")
    assert client_comment.visibility == PostComment.Visibility.EXTERNAL

    detail = client.get(_detail_url(workspace, post, "comments"))
    assert detail.status_code == 200
    assert b"Client feedback" in detail.content
    assert b"Private team note" not in detail.content
    assert b"Request changes" not in detail.content

    resolve = client.post(
        reverse(
            "jrc_production:resolve_content_comment",
            kwargs={"workspace_id": workspace.id, "post_id": post.id, "comment_id": internal.id},
        ),
        {"resolved": "true"},
    )
    assert resolve.status_code == 403
    internal.refresh_from_db()
    assert internal.is_resolved is False


def test_client_does_not_receive_internal_replies(client, workspace, user, content_with_history):
    post = content_with_history
    client_user = User.objects.create_user(
        email="ella@example.test", password="testpass123", name="Ella", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=client_user, workspace=workspace, workspace_role="client")
    parent = PostComment.objects.create(
        post=post, author=user, body="Shared thread", visibility=PostComment.Visibility.EXTERNAL
    )
    PostComment.objects.create(
        post=post,
        author=user,
        parent_comment=parent,
        body="Internal reply",
        visibility=PostComment.Visibility.INTERNAL,
    )
    client.force_login(client_user)

    response = client.get(_detail_url(workspace, post, "comments"))

    assert response.status_code == 200
    assert b"Shared thread" in response.content
    assert b"Internal reply" not in response.content


def test_editor_cannot_resolve_comments(client, workspace, user, content_with_history):
    post = content_with_history
    WorkspaceMembership.objects.filter(user=user, workspace=workspace).update(workspace_role="editor")
    comment = PostComment.objects.create(
        post=post, author=user, body="Open discussion", visibility=PostComment.Visibility.INTERNAL
    )
    client.force_login(user)

    detail = client.get(_detail_url(workspace, post, "comments"))
    assert detail.status_code == 200
    assert b"Mark resolved" not in detail.content

    response = client.post(
        reverse(
            "jrc_production:resolve_content_comment",
            kwargs={"workspace_id": workspace.id, "post_id": post.id, "comment_id": comment.id},
        ),
        {"resolved": "true"},
    )
    assert response.status_code == 403
    comment.refresh_from_db()
    assert comment.is_resolved is False


def test_comment_visibility_uses_the_same_names_everywhere(client, workspace, user, content_with_history):
    """P2-B05 (2l): Team only / Team and client on the form, on every comment and in the hint."""
    post = content_with_history
    PostComment.objects.create(
        post=post, author=user, body="For the client too.", visibility=PostComment.Visibility.EXTERNAL
    )
    WorkspaceMembership.objects.filter(user=user, workspace=workspace).update(workspace_role="manager")
    client.force_login(user)

    page = client.get(_detail_url(workspace, post, "comments")).content.decode()

    assert page.count(">Team only</span>") == 1
    assert page.count(">Team and client</span>") == 1
    assert '<option value="internal" selected>Team only</option>' in page
    assert '<option value="external">Team and client</option>' in page
    assert "Team only comments are not visible to the client." in page
    assert ">Shared</span>" not in page
    assert "Internal comments" not in page


def test_upstream_comment_partials_use_the_same_visibility_names():
    from pathlib import Path

    from django.conf import settings

    templates = Path(settings.BASE_DIR) / "templates" / "approvals" / "partials"
    form = (templates / "comment_form.html").read_text()
    assert "Team and client" in form and "Team only" in form
    assert "Visible to Client" not in form and "Internal Only" not in form
    assert ">Team only</span>" in (templates / "comment_list.html").read_text()
    row = (templates / "_approval_row.html").read_text()
    assert ">Team and client</span>" in row and "shared with client" not in row
