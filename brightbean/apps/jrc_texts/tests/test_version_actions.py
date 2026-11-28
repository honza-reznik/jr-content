"""P2-B24: explicit actions, scoped reads, trash and autosave share one authority."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_texts import services
from apps.jrc_texts.models import TextVersion, TextVersionEvent
from apps.members.models import WorkspaceMembership

pytestmark = pytest.mark.django_db


@pytest.fixture
def versions(workspace, user):
    post = Post.objects.create(workspace=workspace, author=user, title="Versions")
    document = services.create_document(post.pk, user, markdown="One")
    first = document.versions.get()
    second, _ = services.version_action(first.pk, user, "duplicate")
    return post, first, second


@pytest.mark.parametrize("action", ["duplicate", "latest", "trash"])
@pytest.mark.parametrize(
    "role,allowed", [("owner", True), ("manager", True), ("editor", True), ("client", False), ("viewer", False)]
)
def test_actions_respect_text_edit_roles(versions, role, allowed, action):
    post, first, _ = versions
    member = User.objects.create_user(email=f"{role}@example.invalid")
    WorkspaceMembership.objects.create(user=member, workspace=post.workspace, workspace_role=role)
    if allowed or (role == "client" and action == "trash"):
        services.version_action(first.pk, member, action)
    else:
        with pytest.raises(PermissionDenied):
            services.version_action(first.pk, member, action)


def test_duplicate_and_latest_keep_content_identity_and_labels(versions, user):
    post, first, second = versions
    services.name_version(first.pk, user, "Opening")
    promoted, _ = services.version_action(first.pk, user, "latest")
    assert promoted.number == 3 and promoted.pk != first.pk
    assert promoted.based_on_id == first.pk and promoted.content == first.content
    assert promoted.name == "Opening" and promoted.device == ""
    assert first.document.versions.count() == 3
    assert TextVersionEvent.objects.filter(post=post, action="latest").exists()
    with pytest.raises(IntegrityError), transaction.atomic():
        TextVersion.objects.filter(pk=first.pk).update(content={"text": "tampered"})
        # The immutable-version check runs at commit, so force it here.
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_make_latest_rejects_current_latest_at_service_and_http_boundary(versions, user, client):
    post, first, second = versions
    count = TextVersion.objects.count()
    events = TextVersionEvent.objects.count()
    with pytest.raises(ValidationError, match="already the latest"):
        services.version_action(second.pk, user, "latest")
    client.force_login(user)
    endpoint = reverse("jrc_texts:version_action", args=[post.workspace_id, post.pk, second.pk])
    response = client.post(endpoint, {"action": "latest"}, content_type="application/json")
    assert response.status_code == 400
    assert TextVersion.objects.count() == count
    assert TextVersionEvent.objects.count() == events
    # The latest guard considers active versions even when newer numbers are in Trash.
    services.version_action(second.pk, user, "trash")
    with pytest.raises(ValidationError, match="already the latest"):
        services.version_action(first.pk, user, "latest")


def test_trash_last_guard_restore_purge_and_numbers_never_reused(versions, user):
    _, first, second = versions
    services.version_action(second.pk, user, "trash")
    assert not TextVersion.objects.filter(pk=second.pk).exists()
    with pytest.raises(ValidationError, match="only saved"):
        services.version_action(first.pk, user, "trash")
    services.manage_version_trash(second.pk, user)
    assert services.latest_version(first.document_id, user).pk == second.pk
    services.version_action(second.pk, user, "trash")
    services.manage_version_trash(second.pk, user, permanently=True)
    assert not TextVersion.all_objects.filter(pk=second.pk).exists()
    assert TextVersionEvent.objects.filter(action="purge", version__isnull=True).exists()
    next_version, _ = services.version_action(first.pk, user, "duplicate")
    assert next_version.number == 3


def test_purging_a_base_keeps_its_successor_content(versions, user):
    _, first, second = versions
    services.version_action(first.pk, user, "trash")
    services.manage_version_trash(first.pk, user, permanently=True)
    second.refresh_from_db()
    assert second.based_on_id is None and second.text == "One"


def test_action_on_a_permanently_removed_version_reports_a_conflict(versions, user):
    _, first, _ = versions
    services.version_action(first.pk, user, "trash")
    services.manage_version_trash(first.pk, user, permanently=True)
    with pytest.raises(services.ConflictError, match="no longer exists"):
        services.version_action(first.pk, user, "duplicate")


def test_autosave_cannot_amend_a_version_reopened_by_trash(versions, user):
    post, first, second = versions
    saved = services.autosave_text(
        post.pk,
        user,
        kind="script",
        content={"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Open"}]}]},
        base_version_id=second.pk,
        revision=0,
        device="test-device-one",
    ).version
    newest, _ = services.version_action(saved.pk, user, "duplicate")
    services.version_action(newest.pk, user, "trash")
    assert not services.is_open_for(saved, user, "test-device-one")
    services.manage_version_trash(newest.pk, user)
    assert services.latest_version(first.document_id, user).pk == newest.pk


def test_caption_latest_and_trash_sync_the_output(versions, user):
    post, _, _ = versions
    account = create_manual_channel(post.workspace, "instagram", "Local")
    output = PlatformPost.objects.create(post=post, social_account=account)
    first, _ = services.save_caption(post.pk, output.pk, user, "First")
    second, _ = services.save_caption(post.pk, output.pk, user, "Second", base_version_id=first.pk)
    latest, _ = services.version_action(first.pk, user, "latest")
    output.refresh_from_db()
    assert output.platform_specific_caption == "First"
    services.version_action(latest.pk, user, "trash")
    output.refresh_from_db()
    assert output.platform_specific_caption == "Second"
    services.manage_version_trash(latest.pk, user)
    output.refresh_from_db()
    assert output.platform_specific_caption == "First"
    assert latest.document_id == second.document_id


def test_endpoints_scope_actions_and_caption_compare_to_one_document(client, versions, user):
    post, first, _ = versions
    client.force_login(user)
    endpoint = reverse("jrc_texts:version_action", args=[post.workspace_id, post.pk, first.pk])
    response = client.post(endpoint, {"action": "rename", "name": "New name"}, content_type="application/json")
    assert response.status_code == 200 and response.json()["versions"][-1]["name"] == "New name"
    assert client.post(endpoint, {"action": "invalid"}, content_type="application/json").status_code == 400
    foreign = Post.objects.create(workspace=post.workspace, author=user, title="Other")
    other_endpoint = reverse("jrc_texts:version_action", args=[post.workspace_id, foreign.pk, first.pk])
    assert client.post(other_endpoint, {"action": "trash"}, content_type="application/json").status_code == 404
    account = create_manual_channel(post.workspace, "instagram", "Local")
    output = PlatformPost.objects.create(post=post, social_account=account)
    caption, _ = services.save_caption(post.pk, output.pk, user, "Caption")
    caption_url = reverse("jrc_texts:caption_versions", args=[post.workspace_id, post.pk, output.pk])
    assert client.get(caption_url).json()["shown"]["content"] == {"text": "Caption"}
    assert client.get(caption_url, {"version": first.pk}).status_code == 404
    assert client.get(caption_url, {"compare_old": first.pk, "compare_new": caption.pk}).status_code == 404


def test_shared_trash_lists_version_only_in_its_workspace(client, versions, user):
    post, first, _ = versions
    services.version_action(first.pk, user, "trash")
    client.force_login(user)
    response = client.get(reverse("jrc_production:trash"), {"client": post.workspace_id, "type": "version"})
    assert response.status_code == 200
    assert len(response.context["cards"]) == 1 and response.context["cards"][0]["type"] == "version"
    action_url = reverse("jrc_production:trash_action") + f"?client={post.workspace_id}&type=version"
    assert client.post(action_url, {"type": "version", "id": first.pk, "action": "restore"}).status_code == 200
    assert TextVersion.objects.filter(pk=first.pk).exists()


def test_comments_follow_version_trash_and_restore_but_purge_is_permanent(versions, user):
    from apps.approvals.comments import get_comments_for_post
    from apps.approvals.models import PostComment

    post, first, _ = versions
    comment = PostComment.objects.create(post=post, author=user, body="Keep with V1", text_version=first)
    services.version_action(first.pk, user, "trash")
    assert not any(row.pk == comment.pk for row in get_comments_for_post(post, user))
    assert PostComment.objects.filter(pk=comment.pk).exists()
    services.manage_version_trash(first.pk, user)
    assert any(row.pk == comment.pk for row in get_comments_for_post(post, user))
    services.version_action(first.pk, user, "trash")
    services.manage_version_trash(first.pk, user, permanently=True)
    assert not PostComment.objects.filter(pk=comment.pk).exists()


@pytest.mark.parametrize("role", ["client", "viewer"])
@pytest.mark.parametrize("action", ["rename", "duplicate", "latest", "trash", "restore"])
def test_text_version_permissions_at_http_boundary(client, versions, user, role, action):
    post, first, _ = versions
    if action == "restore":
        services.version_action(first.pk, user, "trash")
    WorkspaceMembership.objects.filter(user=user, workspace=post.workspace).update(workspace_role=role)
    client.force_login(user)
    endpoint = reverse("jrc_texts:version_action", args=[post.workspace_id, post.pk, first.pk])
    response = client.post(endpoint, {"action": action, "name": "Probe"}, content_type="application/json")
    allowed = role == "client" and action in {"trash", "restore"}
    assert response.status_code == (200 if allowed else 403)


def test_explicit_ui_copy_is_amended_by_its_next_autosave(versions, user):
    post, first, _ = versions
    copied, _ = services.version_action(first.pk, user, "duplicate", device="test-device-copy")
    result = services.autosave_text(
        post.pk,
        user,
        kind="script",
        content={
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Edited copy"}]}],
        },
        base_version_id=copied.pk,
        revision=copied.revision,
        device="test-device-copy",
    )
    assert result.version.pk == copied.pk and not result.created
    first.refresh_from_db()
    assert first.text == "One"


@pytest.mark.parametrize("action", ["latest", "trash", "restore"])
def test_caption_version_actions_reopen_required_approval(versions, user, action):
    post, _, _ = versions
    post.workspace.approval_workflow_mode = "required_internal"
    post.workspace.save(update_fields=["approval_workflow_mode"])
    account = create_manual_channel(post.workspace, "instagram", "Local")
    output = PlatformPost.objects.create(post=post, social_account=account)
    first, _ = services.save_caption(post.pk, output.pk, user, "First")
    second, _ = services.save_caption(post.pk, output.pk, user, "Second", base_version_id=first.pk)
    if action == "restore":
        services.version_action(second.pk, user, "trash")
    PlatformPost.objects.filter(pk=output.pk).update(status="approved")
    if action == "restore":
        services.manage_version_trash(second.pk, user)
    else:
        services.version_action(first.pk if action == "latest" else second.pk, user, action)
    output.refresh_from_db()
    assert output.status == "pending_review"
