from __future__ import annotations

import json

import pytest
from django.test import Client
from django.utils import timezone

from apps.api_keys import services as key_services
from apps.approvals.models import PostComment
from apps.composer.models import PlatformPost, Post
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.members.models import PERMISSION_KEYS, OrgMembership, WorkspaceMembership


class _SecureClient(Client):
    def generic(self, method, path, *args, **kwargs):
        kwargs["secure"] = True
        return super().generic(method, path, *args, **kwargs)


MCP_URL = "/api/v1/mcp/"
CONTENT_TOOLS = {
    "jrc_add_output",
    "jrc_rename_output",
    "jrc_get_script",
    "jrc_save_script",
    "jrc_get_concept",
    "jrc_save_concept",
    "jrc_get_caption",
    "jrc_save_caption",
    "jrc_list_comments",
    "jrc_add_comment",
    "jrc_get_stage",
}


@pytest.mark.django_db
def test_mcp_adds_and_renames_one_repeated_output(owner_client, owner):
    from apps.jrc_channels.models import ChannelProfile

    _, _, _, account, post, first = owner
    ChannelProfile.objects.create(social_account=account)
    added = _result(
        _call(
            owner_client,
            "jrc_add_output",
            {
                "post_id": str(post.pk),
                "social_account_id": str(account.pk),
                "output_format": first.output_format,
            },
        )
    )
    second_id = added["output_id"]
    assert second_id != str(first.pk)
    renamed = _result(
        _call(
            owner_client,
            "jrc_rename_output",
            {
                "post_id": str(post.pk),
                "platform_post_id": second_id,
                "name": "Second cut",
            },
        )
    )
    outputs = {output["id"]: output for output in renamed["platform_posts"]}
    assert outputs[str(first.pk)]["output_number"] == 1
    assert outputs[second_id]["output_name"] == "Second cut"


def _rpc(method, params=None):
    return {"jsonrpc": "2.0", "method": method, "params": params or {}, "id": 1}


def _call(client, name, arguments):
    response = client.post(
        MCP_URL,
        data=json.dumps(_rpc("tools/call", {"name": name, "arguments": arguments})),
        content_type="application/json",
    )
    assert response.status_code == 200
    return response.json()


def _result(envelope):
    assert "error" not in envelope, envelope
    return json.loads(envelope["result"]["content"][0]["text"])


def test_script_tool_reorders_output_sections_by_id(owner_client, owner):
    from apps.composer.services import add_platform_post

    _, _, _, account, post, first = owner
    second = add_platform_post(post, account, output_format=first.output_format)
    args = {"post_id": str(post.pk)}
    original = {"0": str(first.pk), "1": str(second.pk)}
    created = _result(
        _call(
            owner_client,
            "jrc_save_script",
            {
                **args,
                "markdown": "## Post\n\nFirst\n\n## Post\n\nSecond",
                "output_headings": original,
            },
        )
    )
    assert _result(_call(owner_client, "jrc_get_script", args))["output_headings"] == original
    changed = {"0": str(second.pk), "1": str(first.pk)}
    updated = _result(
        _call(
            owner_client,
            "jrc_save_script",
            {
                **args,
                "markdown": "## Post\n\nSecond\n\n## New title\n\nFirst",
                "output_headings": changed,
                "base_version": created["version"]["id"],
            },
        )
    )
    assert updated["output_headings"] == changed
    historical = _result(_call(owner_client, "jrc_get_script", {**args, "version_id": updated["version"]["id"]}))
    assert historical["output_headings"] == changed
    assert "## Post\n\nSecond" in historical["markdown"]


def test_script_tool_preserves_observed_default_heading_across_output_renames(owner_client, owner):
    from apps.jrc_channels.models import ChannelProfile
    from apps.jrc_production.services import rename_output

    actor, _, _, account, post, output = owner
    ChannelProfile.objects.create(social_account=account)
    args = {"post_id": str(post.pk)}
    output_id = str(output.pk)
    _result(
        _call(
            owner_client,
            "jrc_save_script",
            {
                **args,
                "markdown": f"## {output.output_title}",
                "output_headings": {"0": output_id},
            },
        )
    )
    middle_title = rename_output(post, output.pk, actor, "Middle name").output_title
    base = _result(_call(owner_client, "jrc_get_script", args))
    assert base["markdown"].strip() == f"## {middle_title}"

    latest_title = rename_output(post, output.pk, actor, "Latest name").output_title
    saved = _result(
        _call(
            owner_client,
            "jrc_save_script",
            {
                **args,
                "markdown": base["markdown"].rstrip() + "\n\nNew scene",
                "output_headings": {"0": {"output_id": output_id, "base_index": 0, "base_title": middle_title}},
                "base_version": base["version"]["id"],
            },
        )
    )
    assert saved["markdown"].strip() == f"## {latest_title}\n\nNew scene"


def test_shotlist_comment_tools_respect_the_keys_channel_scope(owner_client, owner):
    from apps.jrc_channels.services import create_manual_channel
    from apps.jrc_production import shotlist
    from apps.jrc_production.services import add_content_channel
    from apps.jrc_production.trash import trash_output

    user, workspace, _, _, post, allowed = owner
    account = create_manual_channel(workspace, "instagram", "Other channel")
    restricted = add_content_channel(post, account.pk, user)
    comments = {}
    for output in (allowed, restricted):
        shotlist.add_item(post, user, "Scene", output_format=str(output.pk))
        version = shotlist.current_version(post, str(output.pk))
        comments[output.pk] = PostComment.objects.create(post=post, author=user, body="Notes", shotlist_version=version)
    trash_output(restricted, user)
    args = {"post_id": str(post.pk)}
    visible, hidden = comments[allowed.pk], comments[restricted.pk]
    assert [comment["id"] for comment in _result(_call(owner_client, "jrc_list_comments", args))] == [str(visible.pk)]
    assert _result(_call(owner_client, "jrc_get_comment_version", {**args, "comment_id": str(visible.pk)}))
    for tool, payload, status in (
        ("jrc_get_comment_version", {"comment_id": str(hidden.pk)}, 404),
        ("jrc_add_comment", {"body": "Reply", "parent_id": str(hidden.pk)}, 404),
        ("jrc_add_comment", {"body": "Note", "shotlist_version_id": str(hidden.shotlist_version_id)}, 422),
    ):
        assert _call(owner_client, tool, {**args, **payload})["error"]["data"]["status"] == status
    assert PostComment.objects.filter(post=post).count() == 2


def _role_client(workspace, account, issuer, role, *, permissions=None, name=None):
    """Issue a key that reflects the issuer's current workspace role."""
    from apps.accounts.models import User

    user = User.objects.create_user(
        email=f"mcp-content-{name or role}@example.com",
        password="testpass123",
        name=f"Content {name or role}",
        tos_accepted_at=timezone.now(),
    )
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role=role)
    key = key_services.issue_api_key(
        workspace=workspace,
        social_accounts=[account],
        issued_by=issuer,
        name=f"mcp-content-{name or role}",
        permissions=list(PERMISSION_KEYS) if permissions is None else permissions,
    )
    key.api_key.issued_by = user
    key.api_key.save(update_fields=["issued_by"])
    return _SecureClient(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}"), user


@pytest.fixture
def owner(db):
    from apps.accounts.models import User
    from apps.organizations.models import Organization
    from apps.social_accounts.models import SocialAccount
    from apps.workspaces.models import Workspace

    user = User.objects.create_user(
        email="mcp-content-owner@example.com",
        password="testpass123",
        name="Content Owner",
        tos_accepted_at=timezone.now(),
    )
    organization = Organization.objects.create(name="MCP Content Org")
    workspace = Workspace.objects.create(name="MCP Content Workspace", organization=organization)
    OrgMembership.objects.create(user=user, organization=organization, org_role=OrgMembership.OrgRole.OWNER)
    membership = WorkspaceMembership.objects.create(
        user=user,
        workspace=workspace,
        workspace_role=WorkspaceMembership.WorkspaceRole.OWNER,
    )
    account = SocialAccount.objects.create(
        workspace=workspace,
        platform="linkedin_personal",
        account_platform_id="li-mcp-content",
        account_name="MCP Content LinkedIn",
        connection_status="connected",
    )
    post = Post.objects.create(workspace=workspace, author=user, title="MCP content", caption="Original caption")
    variant = PlatformPost.objects.create(post=post, social_account=account, status="draft")
    return user, workspace, membership, account, post, variant


@pytest.fixture
def owner_client(owner):
    user, workspace, _, account, _, _ = owner
    key = key_services.issue_api_key(
        workspace=workspace,
        social_accounts=[account],
        issued_by=user,
        name="mcp-content-owner",
        permissions=list(PERMISSION_KEYS),
    )
    return _SecureClient(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}")


@pytest.mark.django_db
def test_content_tools_are_registered_and_stage_is_readable(owner_client, owner):
    _, _, _, _, post, _ = owner
    response = owner_client.post(
        MCP_URL,
        data=json.dumps(_rpc("tools/list")),
        content_type="application/json",
    )
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert names >= CONTENT_TOOLS

    stage = _result(_call(owner_client, "jrc_get_stage", {"post_id": str(post.pk)}))
    assert stage["post_id"] == str(post.pk)
    assert stage["stage"] == "idea"


@pytest.mark.django_db
def test_concept_read_write_like_the_script_p1_b08(owner_client, owner):
    _, workspace, _, account, post, _ = owner
    assert _result(_call(owner_client, "jrc_get_concept", {"post_id": str(post.pk)}))["version"] is None
    saved = _result(_call(owner_client, "jrc_save_concept", {"post_id": str(post.pk), "markdown": "# Idea"}))
    assert saved["status"] == 201 and saved["version"]["source"] == "mcp"
    first_id = saved["version"]["id"]
    second = _result(
        _call(
            owner_client,
            "jrc_save_concept",
            {"post_id": str(post.pk), "markdown": "# Idea 2", "base_version": first_id},
        )
    )
    assert second["status"] == 201 and second["version"]["number"] == 2
    stale = _call(
        owner_client, "jrc_save_concept", {"post_id": str(post.pk), "markdown": "x", "base_version": first_id}
    )
    assert stale["error"]["data"]["status"] == 409
    old = _result(_call(owner_client, "jrc_get_concept", {"post_id": str(post.pk), "version_id": first_id}))
    assert "Idea" in old["markdown"] and old["version"]["number"] == 1
    missing = _call(
        owner_client, "jrc_get_concept", {"post_id": str(post.pk), "version_id": "00000000-0000-0000-0000-000000000000"}
    )
    assert missing["error"]["data"]["status"] == 404
    assert not TextDocument.objects.filter(post=post, kind=TextDocument.Kind.SCRIPT).exists()
    client, _ = _role_client(workspace, account, owner[0], "client")
    denied = _call(client, "jrc_save_concept", {"post_id": str(post.pk), "markdown": "Nope"})
    assert denied["error"]["data"]["status"] == 403
    assert _result(_call(client, "jrc_get_concept", {"post_id": str(post.pk)}))["can_edit"] is False


@pytest.mark.django_db
def test_script_read_write_uses_versions_and_rejects_stale_base(owner_client, owner):
    _, _, _, _, post, _ = owner
    initial = _result(_call(owner_client, "jrc_get_script", {"post_id": str(post.pk)}))
    assert initial["version"] is None
    assert initial["markdown"] is None
    assert initial["output_headings"] == {}

    saved = _result(_call(owner_client, "jrc_save_script", {"post_id": str(post.pk), "markdown": "# First"}))
    first_id = saved["version"]["id"]
    assert saved["status"] == 201
    assert TextVersion.objects.filter(document__post=post, state=TextVersion.State.FINAL).count() == 1

    second = _result(
        _call(
            owner_client,
            "jrc_save_script",
            {"post_id": str(post.pk), "markdown": "# Second", "base_version": first_id},
        )
    )
    assert second["status"] == 201
    assert second["version"]["number"] == 2
    conflict = _call(
        owner_client,
        "jrc_save_script",
        {"post_id": str(post.pk), "markdown": "# Stale", "base_version": first_id},
    )
    assert conflict["error"]["data"]["status"] == 409
    assert TextVersion.objects.filter(document__post=post, state=TextVersion.State.FINAL).count() == 2
    assert TextVersion.objects.filter(document__post=post, state=TextVersion.State.DRAFT).count() == 0
    assert TextDocument.objects.get(post=post, kind=TextDocument.Kind.SCRIPT).versions.latest("number").source == "mcp"


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["concept", "script"])
def test_first_save_after_discarded_editor_draft(owner_client, owner, kind):
    from apps.jrc_texts import services as texts

    user, _, _, _, post, _ = owner
    document = texts.create_document(post.pk, user, kind=kind, markdown="", initial_draft=True)
    draft = document.versions.get(state="draft")
    tool = f"jrc_save_{kind}"
    args = {"post_id": str(post.pk), "markdown": "First saved text"}
    blocked = _call(owner_client, tool, args)
    assert blocked["error"]["data"]["status"] == 409
    texts.discard(draft.pk, user, expected_revision=0)
    stale = _call(owner_client, tool, {**args, "base_version": str(draft.pk)})
    assert stale["error"]["data"]["status"] == 409
    saved = _result(_call(owner_client, tool, args))
    assert saved["status"] == 201 and saved["version"]["number"] == 1
    assert saved["version"]["source"] == "mcp"
    assert _call(owner_client, tool, args)["error"]["data"]["status"] == 409


@pytest.mark.django_db
def test_caption_tools_use_version_service_and_preserve_history(owner_client, owner):
    _, _, _, _, post, variant = owner
    before = _result(
        _call(
            owner_client,
            "jrc_get_caption",
            {"post_id": str(post.pk), "platform_post_id": str(variant.pk)},
        )
    )
    assert before["text"] == "Original caption"
    assert before["version"] is None

    first = _result(
        _call(
            owner_client,
            "jrc_save_caption",
            {"post_id": str(post.pk), "platform_post_id": str(variant.pk), "text": "First caption"},
        )
    )
    assert first["status"] == 201
    first_id = first["version"]["id"]
    second = _result(
        _call(
            owner_client,
            "jrc_save_caption",
            {
                "post_id": str(post.pk),
                "platform_post_id": str(variant.pk),
                "text": "Second caption",
                "base_version": first_id,
            },
        )
    )
    # The service first records the channel's pre-existing caption as version 1.
    assert second["version"]["number"] == 3
    conflict = _call(
        owner_client,
        "jrc_save_caption",
        {
            "post_id": str(post.pk),
            "platform_post_id": str(variant.pk),
            "text": "Stale caption",
            "base_version": first_id,
        },
    )
    assert conflict["error"]["data"]["status"] == 409
    variant.refresh_from_db()
    assert variant.platform_specific_caption == "Second caption"
    versions = TextVersion.objects.filter(document__platform_post=variant, state=TextVersion.State.FINAL)
    assert versions.count() == 3  # Original caption baseline plus two saved edits.
    assert not TextVersion.objects.filter(document__platform_post=variant, state=TextVersion.State.DRAFT).exists()


@pytest.mark.django_db
def test_comment_tools_enforce_write_key_and_hide_internal_comments(owner_client, owner):
    _, workspace, _, account, post, _ = owner
    internal = PostComment.objects.create(
        post=post,
        author=owner[0],
        body="Team only",
        visibility=PostComment.Visibility.INTERNAL,
    )
    external = PostComment.objects.create(
        post=post,
        author=owner[0],
        body="Client visible",
        visibility=PostComment.Visibility.EXTERNAL,
    )
    listed = _result(_call(owner_client, "jrc_list_comments", {"post_id": str(post.pk)}))
    assert {comment["id"] for comment in listed} == {str(internal.pk), str(external.pk)}
    added = _result(
        _call(
            owner_client,
            "jrc_add_comment",
            {"post_id": str(post.pk), "body": "New team note", "visibility": "internal"},
        )
    )
    assert added["body"] == "New team note"
    assert added["visibility"] == "internal"

    from apps.accounts.models import User

    client_user = User.objects.create_user(
        email="mcp-content-client@example.com",
        password="testpass123",
        name="Content Client",
        tos_accepted_at=timezone.now(),
    )
    WorkspaceMembership.objects.create(
        user=client_user,
        workspace=workspace,
        workspace_role=WorkspaceMembership.WorkspaceRole.CLIENT,
    )
    client_key = key_services.issue_api_key(
        workspace=workspace,
        social_accounts=[account],
        issued_by=owner[0],
        name="mcp-content-client",
        permissions=list(PERMISSION_KEYS),
    )
    # Model an existing key after its issuer's role has changed to client.
    client_key.api_key.issued_by = client_user
    client_key.api_key.save(update_fields=["issued_by"])
    client = _SecureClient(HTTP_AUTHORIZATION=f"Bearer {client_key.plaintext_token}")
    client_comments = _result(_call(client, "jrc_list_comments", {"post_id": str(post.pk)}))
    assert [comment["id"] for comment in client_comments] == [str(external.pk)]


@pytest.mark.django_db
def test_content_write_tools_reject_read_only_key(owner, owner_client):
    user, workspace, _, account, post, variant = owner
    read_key = key_services.issue_api_key(
        workspace=workspace,
        social_accounts=[account],
        issued_by=user,
        name="mcp-content-read-only",
        permissions=[],
    )
    read_client = _SecureClient(HTTP_AUTHORIZATION=f"Bearer {read_key.plaintext_token}")
    denied_script = _call(read_client, "jrc_save_script", {"post_id": str(post.pk), "markdown": "Nope"})
    denied_comment = _call(read_client, "jrc_add_comment", {"post_id": str(post.pk), "body": "Nope"})
    assert denied_script["error"]["data"]["status"] == 403
    assert denied_comment["error"]["data"]["status"] == 403
    assert not TextDocument.objects.filter(post=post).exists()
    assert not PostComment.objects.filter(post=post).exists()


@pytest.mark.django_db
def test_content_tools_hide_posts_outside_the_key_allowlist(owner_client, owner):
    from apps.social_accounts.models import SocialAccount

    _, workspace, user_membership, _, _, _ = owner
    foreign_account = SocialAccount.objects.create(
        workspace=workspace,
        platform="instagram",
        account_platform_id="ig-mcp-content-foreign",
        account_name="Foreign account",
        connection_status="connected",
    )
    foreign_post = Post.objects.create(workspace=workspace, author=user_membership.user, title="Foreign content")
    PlatformPost.objects.create(post=foreign_post, social_account=foreign_account, status="draft")

    result = _call(owner_client, "jrc_get_script", {"post_id": str(foreign_post.pk)})
    assert result["error"]["data"]["status"] == 404


@pytest.mark.django_db
def test_write_tools_reject_viewer_client_and_contributor_editing_others(owner):
    user, workspace, _, account, post, variant = owner
    viewer, _ = _role_client(workspace, account, user, WorkspaceMembership.WorkspaceRole.VIEWER, name="viewer")
    client, _ = _role_client(workspace, account, user, WorkspaceMembership.WorkspaceRole.CLIENT, name="client")
    contributor, _ = _role_client(
        workspace, account, user, WorkspaceMembership.WorkspaceRole.CONTRIBUTOR, name="contributor"
    )
    args_by_tool = {
        "jrc_save_script": {"post_id": str(post.pk), "markdown": "Rejected"},
        "jrc_save_caption": {
            "post_id": str(post.pk),
            "platform_post_id": str(variant.pk),
            "text": "Rejected",
        },
    }

    for role_client in (viewer, client):
        for tool, args in args_by_tool.items():
            result = _call(role_client, tool, args)
            assert result["error"]["data"]["status"] == 403

    # Contributor has permission to create content but cannot edit a post
    # authored by someone else.
    for tool, args in args_by_tool.items():
        result = _call(contributor, tool, args)
        assert result["error"]["data"]["status"] == 403

    assert not TextDocument.objects.filter(post=post).exists()
    assert not TextVersion.objects.exists()
    variant.refresh_from_db()
    assert variant.platform_specific_caption is None


@pytest.mark.django_db
def test_every_content_tool_returns_404_outside_workspace_or_key_allowlist(owner, owner_client):
    from apps.organizations.models import Organization
    from apps.social_accounts.models import SocialAccount
    from apps.workspaces.models import Workspace

    user, workspace, _, _, post, variant = owner
    foreign_account = SocialAccount.objects.create(
        workspace=workspace,
        platform="instagram",
        account_platform_id="ig-mcp-content-unlisted",
        account_name="Unlisted account",
        connection_status="connected",
    )
    unlisted_post = Post.objects.create(workspace=workspace, author=user, title="Unlisted content")
    unlisted_variant = PlatformPost.objects.create(post=unlisted_post, social_account=foreign_account, status="draft")

    foreign_organization = Organization.objects.create(name="Other MCP Content Org")
    foreign_workspace = Workspace.objects.create(name="Other MCP Content Workspace", organization=foreign_organization)
    OrgMembership.objects.create(user=user, organization=foreign_organization, org_role=OrgMembership.OrgRole.OWNER)
    WorkspaceMembership.objects.create(
        user=user,
        workspace=foreign_workspace,
        workspace_role=WorkspaceMembership.WorkspaceRole.OWNER,
    )
    foreign_workspace_account = SocialAccount.objects.create(
        workspace=foreign_workspace,
        platform="linkedin_personal",
        account_platform_id="li-mcp-content-foreign-workspace",
        account_name="Other workspace account",
        connection_status="connected",
    )
    foreign_workspace_post = Post.objects.create(
        workspace=foreign_workspace, author=user, title="Other workspace content"
    )
    foreign_workspace_variant = PlatformPost.objects.create(
        post=foreign_workspace_post, social_account=foreign_workspace_account, status="draft"
    )

    def args_for(target_post, target_variant):
        return {
            "jrc_get_script": {"post_id": str(target_post.pk)},
            "jrc_save_script": {"post_id": str(target_post.pk), "markdown": "No"},
            "jrc_get_caption": {
                "post_id": str(target_post.pk),
                "platform_post_id": str(target_variant.pk),
            },
            "jrc_save_caption": {
                "post_id": str(target_post.pk),
                "platform_post_id": str(target_variant.pk),
                "text": "No",
            },
            "jrc_list_comments": {"post_id": str(target_post.pk)},
            "jrc_add_comment": {"post_id": str(target_post.pk), "body": "No"},
            "jrc_get_stage": {"post_id": str(target_post.pk)},
        }

    targets = (
        (unlisted_post, unlisted_variant),
        (foreign_workspace_post, foreign_workspace_variant),
    )
    for target_post, target_variant in targets:
        for tool, args in args_for(target_post, target_variant).items():
            result = _call(owner_client, tool, args)
            assert result["error"]["data"]["status"] == 404, (tool, target_post.pk, result)

    # A channel copy from a different post is also outside the requested post.
    mismatch = _call(
        owner_client,
        "jrc_get_caption",
        {"post_id": str(post.pk), "platform_post_id": str(unlisted_variant.pk)},
    )
    assert mismatch["error"]["data"]["status"] == 404


@pytest.mark.django_db
def test_client_content_reads_hide_drafts_and_internal_comments(owner, owner_client):
    from apps.approvals.models import PostComment
    from apps.jrc_texts import services as text_services

    user, workspace, _, account, post, variant = owner
    client, client_user = _role_client(
        workspace, account, user, WorkspaceMembership.WorkspaceRole.CLIENT, name="read-client"
    )

    script = text_services.create_document(post.pk, user, markdown="# Saved script", source="mcp")
    script_draft = text_services.edit(script.versions.get(state=TextVersion.State.FINAL).pk, user, source="mcp")
    caption, _ = text_services.save_caption(post.pk, variant.pk, user, "Saved caption", source="mcp")
    caption_draft = text_services.edit(caption.pk, user, source="mcp")
    PostComment.objects.create(
        post=post,
        author=user,
        body="Internal only sentinel",
        visibility=PostComment.Visibility.INTERNAL,
    )

    client_script = _result(_call(client, "jrc_get_script", {"post_id": str(post.pk)}))
    client_caption = _result(
        _call(client, "jrc_get_caption", {"post_id": str(post.pk), "platform_post_id": str(variant.pk)})
    )
    client_comments = _result(_call(client, "jrc_list_comments", {"post_id": str(post.pk)}))

    assert client_script["markdown"].strip() == "# Saved script"
    assert client_script["output_headings"] == {}
    assert all(version["id"] != str(script_draft.pk) for version in client_script["versions"])
    assert "Internal only sentinel" not in json.dumps(client_script)
    assert client_caption["text"] == "Saved caption"
    assert all(version["id"] != str(caption_draft.pk) for version in client_caption["versions"])
    assert "Internal only sentinel" not in json.dumps(client_caption)
    assert client_comments == []
    assert client_user.pk != user.pk


@pytest.mark.django_db
def test_mcp_version_comments_metadata_snapshot_and_role_downgrade(owner, owner_client):
    user, workspace, _, _, post, _ = owner
    document = TextDocument.objects.create(post=post, workspace=workspace, kind="script")
    version = TextVersion.objects.create(
        document=document,
        number=1,
        state="final",
        content={
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Exact MCP version"}]}],
        },
        text="Exact MCP version",
        created_by=user,
        finalized_at=timezone.now(),
    )
    added = _result(
        _call(
            owner_client,
            "jrc_add_comment",
            {
                "post_id": str(post.pk),
                "body": "Version from MCP",
                "text_version_id": str(version.pk),
                "version_revision": 0,
            },
        )
    )
    assert added["section"] == "script" and added["version_number"] == 1
    listed = _result(_call(owner_client, "jrc_list_comments", {"post_id": str(post.pk)}))
    assert listed[0]["text_version_id"] == str(version.pk)
    args = {"post_id": str(post.pk), "comment_id": added["id"]}
    result = _result(_call(owner_client, "jrc_get_comment_version", args))
    assert result == {"number": 1, "text": "Exact MCP version"}
    WorkspaceMembership.objects.filter(user=user, workspace=workspace).update(workspace_role="client")
    # P2-B30: as organization owner the user keeps owner rights; the downgrade applies to a member.
    OrgMembership.objects.filter(user=user, organization=workspace.organization).update(org_role="member")
    assert _result(_call(owner_client, "jrc_list_comments", {"post_id": str(post.pk)})) == []
    assert "error" in _call(owner_client, "jrc_get_comment_version", args)


@pytest.mark.django_db
def test_pending_content_stays_out_of_mcp_lists_and_details(owner_client, owner):
    from apps.jrc_production.models import PostProduction

    _, _, _, _, post, _ = owner
    PostProduction.objects.create(post=post, pending_creation=True)
    listed = _result(_call(owner_client, "list_posts", {}))
    assert str(post.pk) not in json.dumps(listed)
    fetched = _call(owner_client, "jrc_get_concept", {"post_id": str(post.pk)})
    assert fetched["error"]["data"]["status"] == 404
