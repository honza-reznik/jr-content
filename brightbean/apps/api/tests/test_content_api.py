# JR Content: přidáno 2026-10-24 (blok F9-B01), AGPL-3.0.
"""REST API for scripts, captions, stages and comments of a content (F9-B01)."""

import json
import pathlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Event
from time import monotonic

import pytest
from django.core.cache import cache
from django.db import connection, connections
from django.test import Client, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.api.routers import content as content_routes
from apps.api_keys.services import issue_api_key
from apps.approvals.models import PostComment
from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production import shotlist
from apps.jrc_production.services import add_content_channel, create_content, rename_output
from apps.jrc_production.trash import trash_content, trash_output
from apps.jrc_texts import services as texts
from apps.jrc_texts.content import normalize_content
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db
ROLES = ["owner", "manager", "editor", "contributor", "client", "viewer"]


@pytest.fixture(autouse=True)
def _jrc_mode():
    cache.delete("agent_api:auth_fail:127.0.0.1")
    with override_settings(JRC_SOCIAL_PROVIDERS_ENABLED=False):
        yield


@pytest.fixture
def workspace(organization, user):
    # P1-B32: stage moves include Review, which exists only where the mode has a review step.
    workspace = Workspace.objects.create(
        organization=organization, name="Content API", approval_workflow_mode="optional"
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role="owner")
    return workspace


@pytest.fixture
def channel(workspace):
    return create_manual_channel(workspace, "instagram", "IG")


@pytest.fixture
def content(workspace, user, channel):
    return create_content(
        workspace,
        "API content",
        user,
        social_account_ids=workspace.social_accounts.filter(jrc_channel__is_enabled=True).values_list("pk", flat=True),
    )


def make_key(workspace, user, accounts=None, permissions=None):
    """Issue a key with all permissions the issuer holds now (or the given subset)."""
    if permissions is None:
        membership = WorkspaceMembership.objects.get(workspace=workspace, user=user)
        permissions = [k for k, v in membership.effective_permissions.items() if v]
    if accounts is None:
        accounts = [pp.social_account for pp in PlatformPost.objects.filter(post__workspace=workspace)]
        accounts = accounts or list(workspace.social_accounts.all())
    # P2-B30: the org owner/admin role is needed only to issue a key; kept, it would make the issuer owner
    # of every workspace. These tests follow the issuer's workspace role: owner while issuing, then a member.
    org_membership = OrgMembership.objects.get(user=user, organization=workspace.organization)
    OrgMembership.objects.filter(pk=org_membership.pk).update(org_role="owner")
    issued = issue_api_key(
        workspace=workspace, social_accounts=accounts, issued_by=user, name="t", permissions=permissions
    )
    OrgMembership.objects.filter(pk=org_membership.pk).update(org_role="member")
    return issued


def api(key, method, path, data=None):
    client = Client(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}")
    kwargs = {"secure": True}
    if data is not None:
        kwargs.update(data=json.dumps(data), content_type="application/json")
    return getattr(client, method)(f"/api/v1/posts/{path}", **kwargs)


@pytest.fixture
def key(workspace, user, org_owner, content):
    return make_key(workspace, user)


# ---------------------------------------------------------------------------
# AK1 script
# ---------------------------------------------------------------------------


def test_script_versions_and_conflicts(key, content):
    empty = api(key, "get", f"{content.pk}/script")
    assert empty.status_code == 200
    assert empty.json()["version"] is None and empty.json()["versions"] == []

    first = api(key, "post", f"{content.pk}/script", {"markdown": "# Hook\n\nFirst take"})
    assert first.status_code == 201, first.content
    v1 = first.json()["version"]
    assert v1["number"] == 1 and v1["source"] == "api"
    assert "First take" in first.json()["markdown"]

    # The script has a version, so the base is mandatory and must be the newest one.
    assert api(key, "post", f"{content.pk}/script", {"markdown": "No base"}).status_code == 409
    second = api(key, "post", f"{content.pk}/script", {"markdown": "Second take", "base_version": v1["id"]})
    assert second.status_code == 201
    v2 = second.json()["version"]
    assert v2["number"] == 2
    stale = api(key, "post", f"{content.pk}/script", {"markdown": "Stale", "base_version": v1["id"]})
    assert stale.status_code == 409
    same = api(key, "post", f"{content.pk}/script", {"markdown": "Second take", "base_version": v2["id"]})
    assert same.status_code == 200 and same.json()["version"]["id"] == v2["id"]

    listing = api(key, "get", f"{content.pk}/script").json()
    assert [v["number"] for v in listing["versions"]] == [2, 1]
    assert listing["markdown"].strip() == "Second take"
    assert listing["output_headings"] == {}
    # The old version is still there, unchanged.
    old = api(key, "get", f"{content.pk}/script?version={v1['id']}").json()
    assert "First take" in old["markdown"]
    other = api(key, "get", f"{content.pk}/script?version=00000000-0000-0000-0000-000000000000")
    assert other.status_code == 404


@pytest.mark.parametrize("kind", ["concept", "script"])
def test_first_save_after_discarded_editor_draft(key, content, user, kind):
    document = texts.create_document(content.pk, user, kind=kind, markdown="", initial_draft=True)
    draft = document.versions.get(state="draft")
    path = f"{content.pk}/{kind}"
    assert api(key, "post", path, {"markdown": "Blocked"}).status_code == 409
    texts.discard(draft.pk, user, expected_revision=0)
    assert api(key, "post", path, {"markdown": "Stale", "base_version": str(draft.pk)}).status_code == 409
    saved = api(key, "post", path, {"markdown": "First saved text"})
    assert saved.status_code == 201
    assert saved.json()["version"]["number"] == 1
    assert saved.json()["version"]["source"] == "api"
    assert api(key, "post", path, {"markdown": "Missing base"}).status_code == 409


def test_script_first_version_with_base_and_unknown_base_conflict(key, content):
    fake = "00000000-0000-0000-0000-000000000001"
    assert api(key, "post", f"{content.pk}/script", {"markdown": "x", "base_version": fake}).status_code == 409
    created = api(key, "post", f"{content.pk}/script", {"markdown": "x"})
    assert created.status_code == 201
    assert api(key, "post", f"{content.pk}/script", {"markdown": "y", "base_version": fake}).status_code == 409


def test_script_validation_and_editor_draft(key, content, user):
    first = api(key, "post", f"{content.pk}/script", {"markdown": "One"}).json()["version"]
    # Over the size limit: refused before any service runs.
    too_big = api(key, "post", f"{content.pk}/script", {"markdown": "x" * 1_000_001, "base_version": first["id"]})
    assert too_big.status_code == 422
    assert api(key, "post", f"{content.pk}/script", {"base_version": first["id"]}).status_code == 422
    # Somebody working in the editor blocks a parallel write instead of losing the draft.
    texts.edit(first["id"], user)
    blocked = api(key, "post", f"{content.pk}/script", {"markdown": "Two", "base_version": first["id"]})
    assert blocked.status_code == 409
    assert TextVersion.objects.filter(document__post=content, state="draft").count() == 1
    # A draft never appears in the API.
    assert [v["number"] for v in api(key, "get", f"{content.pk}/script").json()["versions"]] == [1]


def test_concept_versions_like_the_script_p1_b08(key, content, workspace, user, org_owner):
    """P1-B08: /concept has the script's shape and rules and never touches the script."""
    from apps.api_keys.models import ApiKeyAuditLog

    assert api(key, "get", f"{content.pk}/concept").json()["version"] is None
    first = api(key, "post", f"{content.pk}/concept", {"markdown": "Idea: three plants"})
    assert first.status_code == 201, first.content
    v1 = first.json()["version"]
    assert v1["number"] == 1 and v1["source"] == "api"
    assert api(key, "post", f"{content.pk}/concept", {"markdown": "No base"}).status_code == 409
    second = api(key, "post", f"{content.pk}/concept", {"markdown": "Idea: four", "base_version": v1["id"]})
    assert second.status_code == 201 and second.json()["version"]["number"] == 2
    same = api(
        key, "post", f"{content.pk}/concept", {"markdown": "Idea: four", "base_version": second.json()["version"]["id"]}
    )
    assert same.status_code == 200
    old = api(key, "get", f"{content.pk}/concept?version={v1['id']}").json()
    assert "three plants" in old["markdown"]
    assert api(key, "get", f"{content.pk}/script").json()["versions"] == []
    assert TextDocument.objects.get(post=content, kind="concept").versions.filter(state="final").count() == 2
    # An open editor draft blocks the write; the concept draft never appears in the API.
    texts.edit(second.json()["version"]["id"], user)
    blocked = api(
        key, "post", f"{content.pk}/concept", {"markdown": "x", "base_version": second.json()["version"]["id"]}
    )
    assert blocked.status_code == 409
    assert [v["number"] for v in api(key, "get", f"{content.pk}/concept").json()["versions"]] == [2, 1]
    actions = set(ApiKeyAuditLog.objects.filter(api_key=key.api_key).values_list("action", flat=True))
    assert {"concept.write", "concept.write.409"} <= actions
    # A client key reads the concept but cannot write it (same as the script).
    ella = User.objects.create_user(email="concept-client@example.com", password="x")
    WorkspaceMembership.objects.create(workspace=workspace, user=ella, workspace_role="client")
    OrgMembership.objects.create(user=ella, organization=workspace.organization, org_role="owner")
    client_key = make_key(workspace, ella)
    assert api(client_key, "get", f"{content.pk}/concept").json()["can_edit"] is False
    assert api(client_key, "post", f"{content.pk}/concept", {"markdown": "Nope"}).status_code == 403


# ---------------------------------------------------------------------------
# AK2 captions
# ---------------------------------------------------------------------------


def variant_of(content):
    return content.platform_posts.get()


def test_caption_versions_copy_and_limit(key, content):
    variant = variant_of(content)
    path = f"{content.pk}/captions/{variant.pk}"
    listing = api(key, "get", f"{content.pk}/captions").json()
    assert [c["platform_post_id"] for c in listing] == [str(variant.pk)]
    assert listing[0]["char_limit"] == 2200 and listing[0]["version"] is None

    created = api(key, "post", path, {"text": "Hello 🌱"})
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["text"] == "Hello 🌱" and body["char_count"] == 7
    # An empty channel starts with its first actual caption, without an empty baseline.
    assert [v["number"] for v in body["versions"]] == [1]
    variant.refresh_from_db()
    assert variant.platform_specific_caption == "Hello 🌱"

    # Stale and missing bases conflict; a patch with the right base is a new version.
    assert api(key, "post", path, {"text": "No base"}).status_code == 409
    v1 = body["version"]["id"]
    patched = api(key, "patch", path, {"text": "Second", "base_version": v1})
    assert patched.status_code == 201 and patched.json()["version"]["number"] == 2
    assert api(key, "patch", path, {"text": "Stale", "base_version": v1}).status_code == 409
    same = api(key, "post", path, {"text": "Second", "base_version": patched.json()["version"]["id"]})
    assert same.status_code == 200
    variant.refresh_from_db()
    assert variant.platform_specific_caption == "Second"
    assert TextVersion.objects.filter(document__platform_post=variant, state="final").count() == 2

    # Over the Instagram limit: nothing changes.
    long_text = "x" * 2201
    over = api(key, "post", path, {"text": long_text, "base_version": patched.json()["version"]["id"]})
    assert over.status_code == 422 and "2200" in over.json()["detail"]
    variant.refresh_from_db()
    assert variant.platform_specific_caption == "Second"
    exact = api(key, "post", path, {"text": "y" * 2200, "base_version": patched.json()["version"]["id"]})
    assert exact.status_code == 201
    assert api(key, "get", path).json()["char_count"] == 2200


def test_caption_channel_scope(workspace, user, org_owner, content, channel):
    other_channel = create_manual_channel(workspace, "tiktok", "TT")
    other_variant = PlatformPost.objects.create(post=content, social_account=other_channel)
    # A key that covers every copy reads and writes; one without the second account sees neither.
    wide = make_key(workspace, user, accounts=[channel, other_channel])
    narrow = make_key(workspace, user, accounts=[channel])
    assert api(wide, "get", f"{content.pk}/captions/{other_variant.pk}").status_code == 200
    assert api(narrow, "get", f"{content.pk}/captions/{other_variant.pk}").status_code == 404
    assert api(narrow, "post", f"{content.pk}/captions/{other_variant.pk}", {"text": "x"}).status_code == 404
    # Stage moves touch every copy, so they need the whole allowlist as well.
    assert api(narrow, "get", f"{content.pk}/stage").status_code == 404
    # Caption mutations and reads through the API still target enabled channels.
    other_channel.jrc_channel.is_enabled = False
    other_channel.jrc_channel.save()
    assert api(wide, "get", f"{content.pk}/captions/{other_variant.pk}").status_code == 404
    assert len(api(wide, "get", f"{content.pk}/captions").json()) == 1


def test_caption_of_another_content_is_404(key, workspace, user, content):
    other = create_content(
        workspace,
        "Second",
        user,
        social_account_ids=workspace.social_accounts.filter(jrc_channel__is_enabled=True).values_list("pk", flat=True),
    )
    foreign_variant = other.platform_posts.get()
    assert api(key, "get", f"{content.pk}/captions/{foreign_variant.pk}").status_code == 404


def test_no_other_api_path_rewrites_or_deletes_a_versioned_caption(key, content):
    """AK2: history survives every other route of the API and MCP."""
    variant = variant_of(content)
    saved = api(key, "post", f"{content.pk}/captions/{variant.pk}", {"text": "Versioned"}).json()
    versions_before = list(
        TextVersion.objects.filter(document__platform_post=variant).values_list("pk", "text", "number")
    )

    patch = api(key, "patch", f"{content.pk}", {"caption": "Upstream overwrite attempt"})
    assert patch.status_code == 422 and "/captions/{channel_copy_id}" in patch.json()["detail"]
    variant.refresh_from_db()
    assert variant.platform_specific_caption == "Versioned"
    assert variant.effective_caption == "Versioned"
    assert api(key, "get", f"{content.pk}/captions/{variant.pk}").json()["text"] == saved["text"]
    assert list(TextVersion.objects.filter(document__platform_post=variant).values_list("pk", "text", "number")) == (
        versions_before
    )

    # A whole post has no delete route; an output goes to Trash with its saved work (P2-B26).
    # Shotlist items (P1-B09) are separate rows and never touch captions.
    spec = Client(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}").get("/api/v1/openapi.json", secure=True)
    paths = spec.json()["paths"]
    assert {p for p, ops in paths.items() if "delete" in ops and "/posts" in p} == {
        "/api/v1/posts/{post_id}/channels/{platform_post_id}",
        "/api/v1/posts/{post_id}/shotlist/{item_id}",
    }
    assert api(key, "delete", f"{content.pk}/channels/{variant.pk}").status_code == 200
    assert api(key, "delete", f"{content.pk}").status_code in (404, 405)
    assert PlatformPost.all_objects.filter(pk=variant.pk, trashed_at__isnull=False).exists()
    assert (
        list(TextVersion.objects.filter(document__platform_post=variant).values_list("pk", "text", "number"))
        == versions_before
    )

    # Static guard: only the text service writes a channel caption after creation.
    root = pathlib.Path(__file__).resolve().parents[2]
    offenders = [
        str(path.relative_to(root))
        for folder in ("api", "mcp")
        for path in (root / folder).rglob("*.py")
        if "tests" not in path.parts and "platform_specific_caption" in path.read_text()
    ]
    assert offenders == []


# ---------------------------------------------------------------------------
# AK3 stage
# ---------------------------------------------------------------------------


def test_stage_read_and_move(key, content):
    stage = api(key, "get", f"{content.pk}/stage").json()
    assert stage["stage"] == "idea" and "script" in stage["available_moves"]
    moved = api(key, "post", f"{content.pk}/stage", {"stage": "script", "expected_stage": "idea"})
    assert moved.status_code == 200 and moved.json()["stage"] == "script"
    assert api(key, "post", f"{content.pk}/stage", {"stage": "shooting", "expected_stage": "idea"}).status_code == 409
    assert api(key, "post", f"{content.pk}/stage", {"stage": "nonsense", "expected_stage": "script"}).status_code == 422
    # Approval needs a move the role may make from this stage.
    refused = api(key, "post", f"{content.pk}/stage", {"stage": "approved", "expected_stage": "script"})
    # P2-B23: the same concrete reason as on the board, not a general "not allowed".
    assert refused.status_code == 403 and "Send it to Review first." in refused.json()["detail"]
    # Ready needs a date; the board's own rule says 403 first because the stage is not reachable.
    review = api(key, "post", f"{content.pk}/stage", {"stage": "review", "expected_stage": "script"})
    assert review.status_code == 200 and review.json()["stage"] == "review"
    assert api(key, "get", f"{content.pk}/stage").json()["stage"] == "review"


# ---------------------------------------------------------------------------
# AK4 comments
# ---------------------------------------------------------------------------


def test_comments_internal_external_and_replies(workspace, user, org_owner, content):
    team = make_key(workspace, user)
    client_user = User.objects.create_user(email="client-api@example.test")
    WorkspaceMembership.objects.create(workspace=workspace, user=client_user, workspace_role="client")
    OrgMembership.objects.create(user=client_user, organization=workspace.organization, org_role="owner")
    client_key = make_key(workspace, client_user)

    internal = api(team, "post", f"{content.pk}/comments", {"body": "Team only"})
    assert internal.status_code == 201 and internal.json()["visibility"] == "internal"
    shared = api(team, "post", f"{content.pk}/comments", {"body": "For client", "visibility": "external"})
    assert shared.json()["visibility"] == "external"
    secret_reply = api(
        team, "post", f"{content.pk}/comments", {"body": "SECRET REPLY", "parent_id": internal.json()["id"]}
    )
    assert secret_reply.json()["visibility"] == "internal"
    open_reply = api(team, "post", f"{content.pk}/comments", {"body": "Open reply", "parent_id": shared.json()["id"]})
    assert open_reply.status_code == 201

    team_view = api(team, "get", f"{content.pk}/comments").json()
    assert {c["body"] for c in team_view} == {"Team only", "For client"}
    client_view = api(client_key, "get", f"{content.pk}/comments")
    text = client_view.content.decode()
    assert "Team only" not in text and "SECRET REPLY" not in text
    assert [c["body"] for c in client_view.json()] == ["For client"]
    assert [r["body"] for r in client_view.json()[0]["replies"]] == ["Open reply"]

    # A client cannot write internal comments nor reply into an internal thread.
    mine = api(client_key, "post", f"{content.pk}/comments", {"body": "From client", "visibility": "internal"})
    assert mine.status_code == 201 and mine.json()["visibility"] == "external"
    hidden_parent = api(
        client_key, "post", f"{content.pk}/comments", {"body": "Probe", "parent_id": internal.json()["id"]}
    )
    assert hidden_parent.status_code == 404
    assert not PostComment.objects.filter(body="Probe").exists()
    assert api(team, "post", f"{content.pk}/comments", {"body": "   "}).status_code == 422
    assert api(team, "post", f"{content.pk}/comments", {"body": "x", "visibility": "secret"}).status_code == 422


# ---------------------------------------------------------------------------
# AK5 permissions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("own", [True, False])
def test_role_matrix_matches_the_ui(workspace, user, org_owner, content, role, own):
    if not own:
        Post.objects.filter(pk=content.pk).update(author=User.objects.create_user(email="author@example.test"))
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    key = make_key(workspace, user)
    can_write_text = role in ("owner", "manager", "editor") or (role == "contributor" and own)
    can_move = can_write_text or (role == "client" and own)
    variant = variant_of(content)

    script = api(key, "get", f"{content.pk}/script")
    assert script.status_code == 200 and script.json()["can_edit"] == can_write_text
    assert api(key, "get", f"{content.pk}/captions/{variant.pk}").status_code == 200
    assert api(key, "get", f"{content.pk}/comments").status_code == 200
    stage = api(key, "get", f"{content.pk}/stage").json()
    # P2-B49 (JRC-78): the client may plan (Ready) any content of its client, not only its own.
    assert bool(stage["available_moves"]) == (can_move or role == "client")

    write_script = api(key, "post", f"{content.pk}/script", {"markdown": "Role text"})
    assert write_script.status_code == (201 if can_write_text else 403)
    write_caption = api(key, "post", f"{content.pk}/captions/{variant.pk}", {"text": "Role caption"})
    assert write_caption.status_code == (201 if can_write_text else 403)
    move = api(key, "post", f"{content.pk}/stage", {"stage": "script", "expected_stage": "idea"})
    assert move.status_code == (200 if can_move else 403)
    comment = api(key, "post", f"{content.pk}/comments", {"body": "Role comment"})
    # Viewer keys hold neither create_posts nor approve_posts, so they are read-only.
    assert comment.status_code == (403 if role == "viewer" else 201)
    if role != "viewer":
        assert comment.json()["visibility"] == ("external" if role == "client" else "internal")
    if not can_write_text:
        assert not TextDocument.objects.filter(post=content).exists()
        variant.refresh_from_db()
        assert variant.platform_specific_caption is None


def test_key_permissions_narrow_the_issuer(workspace, user, org_owner, content):
    variant = variant_of(content)
    read_only = make_key(workspace, user, permissions=["view_analytics"])
    assert api(read_only, "get", f"{content.pk}/script").status_code == 200
    assert api(read_only, "post", f"{content.pk}/script", {"markdown": "x"}).status_code == 403
    assert api(read_only, "post", f"{content.pk}/captions/{variant.pk}", {"text": "x"}).status_code == 403
    assert api(read_only, "get", f"{content.pk}/comments").status_code == 200
    assert api(read_only, "post", f"{content.pk}/comments", {"body": "Analytics key"}).status_code == 403
    assert not PostComment.objects.filter(body="Analytics key").exists()
    assert (
        api(read_only, "post", f"{content.pk}/stage", {"stage": "script", "expected_stage": "idea"}).status_code == 403
    )

    writer = make_key(workspace, user, permissions=["create_posts"])
    assert api(writer, "post", f"{content.pk}/comments", {"body": "Writer key"}).status_code == 201
    assert api(writer, "post", f"{content.pk}/script", {"markdown": "x"}).status_code == 201
    # The owner could approve in the UI; this key was not granted approve_posts.
    assert api(writer, "post", f"{content.pk}/stage", {"stage": "review", "expected_stage": "idea"}).status_code == 200
    stage = api(writer, "get", f"{content.pk}/stage").json()
    assert "approved" not in stage["available_moves"]
    assert (
        api(writer, "post", f"{content.pk}/stage", {"stage": "approved", "expected_stage": "review"}).status_code == 403
    )


def test_demoted_issuer_shrinks_the_key(workspace, user, org_owner, content):
    key = make_key(workspace, user)
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role="viewer")
    assert api(key, "post", f"{content.pk}/script", {"markdown": "x"}).status_code == 403
    # The key's grants shrink with the issuer's current role, comments included.
    assert api(key, "post", f"{content.pk}/comments", {"body": "Demoted"}).status_code == 403
    assert api(key, "get", f"{content.pk}/script").status_code == 200


def test_foreign_workspace_and_anonymous(workspace, user, org_owner, content, organization):
    other_ws = Workspace.objects.create(organization=organization, name="Foreign")
    WorkspaceMembership.objects.create(workspace=other_ws, user=user, workspace_role="owner")
    create_manual_channel(other_ws, "instagram", "Foreign IG")
    foreign = create_content(
        other_ws,
        "Foreign content",
        user,
        social_account_ids=other_ws.social_accounts.filter(jrc_channel__is_enabled=True).values_list("pk", flat=True),
    )
    key = make_key(workspace, user)
    fvariant = foreign.platform_posts.get()
    for method, path, data in [
        ("get", f"{foreign.pk}/script", None),
        ("post", f"{foreign.pk}/script", {"markdown": "x"}),
        ("get", f"{foreign.pk}/captions", None),
        ("get", f"{foreign.pk}/captions/{fvariant.pk}", None),
        ("post", f"{foreign.pk}/captions/{fvariant.pk}", {"text": "x"}),
        ("get", f"{foreign.pk}/stage", None),
        ("post", f"{foreign.pk}/stage", {"stage": "script", "expected_stage": "idea"}),
        ("get", f"{foreign.pk}/comments", None),
        ("post", f"{foreign.pk}/comments", {"body": "x"}),
    ]:
        assert api(key, method, path, data).status_code == 404, (method, path)
    assert not TextDocument.objects.filter(post=foreign).exists()
    assert not PostComment.objects.filter(post=foreign).exists()
    anonymous = Client().get(f"/api/v1/posts/{content.pk}/script", secure=True)
    assert anonymous.status_code == 401


def test_openapi_documents_the_content_routes(key):
    spec = Client(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}").get("/api/v1/openapi.json", secure=True).json()
    paths = spec["paths"]
    for suffix, methods in {
        "/script": {"get", "post"},
        "/concept": {"get", "post"},
        "/captions": {"get"},
        "/captions/{platform_post_id}": {"get", "post", "patch"},
        "/stage": {"get", "post"},
        "/comments": {"get", "post"},
    }.items():
        entry = paths[f"/api/v1/posts/{{post_id}}{suffix}"]
        assert methods <= set(entry)
        assert all(entry[m].get("summary") for m in methods)
    assert "base_version" in json.dumps(spec["components"]["schemas"]["ScriptWrite"])


def test_audit_rows_for_writes_and_failures(key, content):
    from apps.api_keys.models import ApiKeyAuditLog

    api(key, "post", f"{content.pk}/script", {"markdown": "Audited"})
    api(key, "post", f"{content.pk}/script", {"markdown": "Conflict"})
    actions = set(ApiKeyAuditLog.objects.filter(api_key=key.api_key).values_list("action", flat=True))
    assert {"script.write", "script.write.409"} <= actions


# ---------------------------------------------------------------------------
# Captions through the upstream post routes
# ---------------------------------------------------------------------------


def test_upstream_post_routes_cannot_write_unversioned_captions(key, workspace, user, channel, content):
    account_id = str(channel.pk)
    created = api(key, "post", "", {"social_account_id": account_id, "caption": "Base caption", "action": "draft"})
    assert created.status_code == 201, created.content
    new_id = created.json()["id"]

    # An override caption would create channel text without a version.
    override = api(
        key,
        "post",
        "",
        {
            "social_account_id": account_id,
            "caption": "Base",
            "action": "draft",
            "platform_overrides": [{"social_account_id": account_id, "caption": "Override"}],
        },
    )
    assert override.status_code == 422 and "/captions/" in override.json()["detail"]
    assert Post.objects.filter(workspace=workspace).count() == 2  # fixture content + the one created above
    # Title and first comment overrides are not versioned texts and stay possible.
    title_only = api(
        key,
        "post",
        "",
        {
            "social_account_id": account_id,
            "caption": "Base",
            "action": "draft",
            "platform_overrides": [{"social_account_id": account_id, "title": "Channel title"}],
        },
    )
    assert title_only.status_code == 201

    # PATCH of the caption is refused before the first version and after it.
    before = api(key, "patch", new_id, {"caption": "Changed before history"})
    assert before.status_code == 422
    assert Post.objects.get(pk=new_id).caption == "Base caption"
    variant = Post.objects.get(pk=new_id).platform_posts.get()
    assert api(key, "get", f"{new_id}/captions/{variant.pk}").json()["text"] == "Base caption"
    api(key, "post", f"{new_id}/captions/{variant.pk}", {"text": "Versioned"})
    after = api(key, "patch", new_id, {"caption": "Changed after history"})
    assert after.status_code == 422
    # Other fields of the same PATCH still work.
    assert api(key, "patch", new_id, {"title": "New title"}).status_code == 200
    variant.refresh_from_db()
    assert variant.platform_specific_caption == "Versioned"
    assert Post.objects.get(pk=new_id).caption == "Base caption"


# P1-B06: content without channels and explicitly selected channel sets.
def test_create_channel_less_content_script_comments_stage_and_idempotency(key, workspace):
    response = api(key, "post", "", {"title": "Unassigned idea", "idempotency_key": "unassigned"})
    assert response.status_code == 201, response.content
    post_id = response.json()["id"]
    assert response.json()["platform_posts"] == []
    assert api(key, "post", "", {"title": "Unassigned idea", "idempotency_key": "unassigned"}).json()["id"] == post_id
    assert api(key, "get", post_id).status_code == 200
    assert api(key, "get", f"{post_id}/captions").json() == []
    assert api(key, "post", f"{post_id}/script", {"markdown": "# A channel can wait"}).status_code == 201
    assert api(key, "post", f"{post_id}/comments", {"body": "Keep this idea"}).status_code == 201
    assert len(api(key, "get", f"{post_id}/comments").json()) == 1
    stage = api(key, "get", f"{post_id}/stage").json()
    assert set(stage["available_moves"]) == {"script", "shooting", "editing"}
    moved = api(key, "post", f"{post_id}/stage", {"stage": "editing", "expected_stage": "idea"})
    assert moved.status_code == 200 and moved.json()["stage"] == "editing"
    review = api(key, "post", f"{post_id}/stage", {"stage": "review", "expected_stage": "editing"})
    assert review.status_code == 422 and "Add a channel" in review.json()["detail"]
    schedule = api(key, "post", f"{post_id}/schedule", {"scheduled_at": "2099-01-01T12:00:00Z"})
    assert schedule.status_code == 422 and "Add a channel" in schedule.json()["detail"]
    assert (
        api(
            key, "post", "", {"title": "No schedule", "action": "schedule", "scheduled_at": "2099-01-01T12:00:00Z"}
        ).status_code
        == 422
    )
    assert not Post.objects.filter(workspace=workspace, title="No schedule").exists()


def test_multi_channel_creation_scope_and_overrides(workspace, user, channel, org_owner):
    second = create_manual_channel(workspace, "custom", "Web")
    key = make_key(workspace, user, accounts=[channel, second])
    payload = {"title": "Two explicit channels", "social_account_ids": [str(channel.pk), str(second.pk)]}
    response = api(key, "post", "", payload)
    assert response.status_code == 201, response.content
    assert {p["social_account_id"] for p in response.json()["platform_posts"]} == {str(channel.pk), str(second.pk)}
    narrow = make_key(workspace, user, accounts=[channel])
    assert api(narrow, "post", "", payload).status_code == 403
    assert api(narrow, "get", response.json()["id"]).status_code == 404
    both = {**payload, "social_account_id": str(channel.pk)}
    assert api(key, "post", "", both).status_code == 422
    assert api(key, "post", "", {"social_account_ids": [str(channel.pk), str(channel.pk)]}).status_code == 422
    assert (
        api(
            key,
            "post",
            "",
            {**payload, "platform_overrides": [{"social_account_id": str(second.pk), "caption": "Unversioned"}]},
        ).status_code
        == 422
    )
    assert Post.objects.filter(title="Two explicit channels").count() == 1


def test_explicit_api_channel_add_remove_and_allowlist(workspace, user, channel, org_owner):
    second = create_manual_channel(workspace, "custom", "Web")
    key = make_key(workspace, user, accounts=[channel, second])
    narrow = make_key(workspace, user, accounts=[channel])
    post = api(key, "post", "", {"title": "Add later"}).json()
    post_id = post["id"]
    assert api(narrow, "post", f"{post_id}/channels", {"social_account_id": str(second.pk)}).status_code == 403
    added = api(key, "post", f"{post_id}/channels", {"social_account_id": str(second.pk)})
    assert added.status_code == 200, added.content
    copy_id = added.json()["platform_posts"][0]["id"]
    assert (
        api(key, "post", f"{post_id}/channels", {"social_account_id": str(second.pk)}).json()["platform_posts"][0]["id"]
        == copy_id
    )
    assert api(narrow, "delete", f"{post_id}/channels/{copy_id}").status_code == 404
    removed = api(key, "delete", f"{post_id}/channels/{copy_id}")
    assert removed.status_code == 200 and removed.json()["platform_posts"] == []
    # Last copy removed: workspace access still reaches script and comments.
    assert api(narrow, "get", f"{post_id}/script").status_code == 200
    added = api(key, "post", f"{post_id}/channels", {"social_account_id": str(channel.pk)})
    copy_id = added.json()["platform_posts"][0]["id"]
    assert api(key, "post", f"{post_id}/captions/{copy_id}", {"text": "Keep history"}).status_code == 201
    removed = api(key, "delete", f"{post_id}/channels/{copy_id}")
    assert removed.status_code == 200 and removed.json()["platform_posts"] == []
    output = PlatformPost.all_objects.get(pk=copy_id)
    assert output.trashed_at is not None
    assert output.jrc_texts.get().versions.filter(text="Keep history").exists()


@pytest.mark.parametrize("role", ["client", "viewer"])
def test_api_hides_content_and_outputs_in_trash(workspace, user, content, channel, org_owner, role):
    member = User.objects.create_user(email=f"trash-{role}@example.invalid")
    WorkspaceMembership.objects.create(workspace=workspace, user=member, workspace_role=role)
    OrgMembership.objects.create(user=member, organization=workspace.organization)
    key = make_key(workspace, member, accounts=[channel])
    output = content.platform_posts.get()
    caption_url = f"{content.pk}/captions/{output.pk}"
    assert api(key, "get", caption_url).status_code == 200
    trash_output(output, user)
    assert api(key, "get", caption_url).status_code == 404
    assert api(key, "get", str(content.pk)).json()["platform_posts"] == []
    trash_content(content, user)
    assert api(key, "get", str(content.pk)).status_code == 404
    assert api(key, "get", f"{content.pk}/script").status_code == 404


@pytest.mark.parametrize(
    "role, grants, status",
    [
        ("client", ["move_to_trash"], 200),
        ("client", ["approve_posts"], 403),
        ("editor", ["create_posts", "edit_others_posts"], 200),
        ("viewer", ["move_to_trash", "create_posts", "edit_others_posts"], 403),
    ],
)
def test_output_trash_requires_both_the_role_and_key_grant(workspace, content, role, grants, status):
    actor = User.objects.create_user(email="rest-trash@example.invalid")
    WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role=role)
    OrgMembership.objects.create(user=actor, organization=workspace.organization)
    key = make_key(workspace, actor, permissions=grants)
    output = content.platform_posts.get()

    response = api(key, "delete", f"{content.pk}/channels/{output.pk}")
    assert response.status_code == status
    output.refresh_from_db()
    assert output.trashed_by == (actor if status == 200 else None)


def test_output_trash_key_cannot_take_a_planned_output_out_of_the_schedule(workspace, user, content, org_owner):
    output = content.platform_posts.get()
    output.scheduled_at = timezone.now() + timedelta(days=1)
    output.save(update_fields=["scheduled_at"])
    key = make_key(workspace, user, permissions=["create_posts", "move_to_trash"])
    response = api(key, "delete", f"{content.pk}/channels/{output.pk}")
    assert response.status_code == 403
    assert "Only someone who can schedule content" in response.json()["detail"]
    assert PlatformPost.objects.filter(pk=output.pk).exists()


def test_channel_api_respects_key_and_issuer_permissions(key, workspace, user, channel):
    post_id = api(key, "post", "", {"title": "Limited key"}).json()["id"]
    read_only = make_key(workspace, user, accounts=[channel], permissions=[])
    assert api(read_only, "post", f"{post_id}/channels", {"social_account_id": str(channel.pk)}).status_code == 403
    # Contributor cannot attach a channel to another author's content.
    member = User.objects.create_user(email="channel-contributor@example.test")
    WorkspaceMembership.objects.create(workspace=workspace, user=member, workspace_role="contributor")
    OrgMembership.objects.create(user=member, organization=workspace.organization, org_role="owner")
    contributor_key = make_key(workspace, member, accounts=[channel])
    assert (
        api(contributor_key, "post", f"{post_id}/channels", {"social_account_id": str(channel.pk)}).status_code == 403
    )
    # A workspace-scoped unassigned content UUID cannot cross workspaces.
    other = Workspace.objects.create(organization=workspace.organization, name="Other workspace")
    WorkspaceMembership.objects.create(workspace=other, user=user, workspace_role="owner")
    foreign = create_content(other, "Foreign unassigned", user)
    assert api(key, "get", str(foreign.pk)).status_code == 404


def test_openapi_documents_unassigned_and_channel_routes(key):
    spec = Client(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}").get("/api/v1/openapi.json", secure=True).json()
    schema = spec["components"]["schemas"]["CreatePostRequest"]
    assert "social_account_id" not in schema.get("required", [])
    assert "social_account_ids" in schema["properties"]
    assert "/api/v1/posts/{post_id}/channels" in spec["paths"]
    assert "delete" in spec["paths"]["/api/v1/posts/{post_id}/channels/{platform_post_id}"]


def test_repeated_output_api_renames_and_writes_shotlist_by_id(key, content, channel):
    path = f"{content.pk}/channels"
    created = api(
        key,
        "post",
        path,
        {"social_account_id": str(channel.pk), "output_format": "short_form", "allow_duplicate": True},
    )
    assert created.status_code == 200, created.content
    outputs = created.json()["platform_posts"]
    assert {pp["output_label"] for pp in outputs} == {"Instagram · Reel 1", "Instagram · Reel 2"}
    first, second = sorted(outputs, key=lambda pp: pp["output_number"])
    renamed = api(key, "patch", f"{path}/{second['id']}", {"name": "Intro Reel"})
    assert renamed.status_code == 200, renamed.content
    assert {pp["output_label"] for pp in renamed.json()["platform_posts"]} == {
        "Instagram · Reel 1",
        "Instagram · Intro Reel",
    }
    script = api(key, "get", f"{content.pk}/script").json()
    assert [section["id"] for section in script["output_sections"]] == [first["id"], second["id"]]
    assert script["output_sections"][1]["label"] == "Instagram · Intro Reel · IG"
    for output, scene in ((first, "Street"), (second, "Studio")):
        result = api(key, "post", f"{content.pk}/shotlist", {"text": scene, "platform_post_id": output["id"]})
        assert result.status_code == 201, result.content
        assert result.json()["item"]["platform_post_id"] == output["id"]
    second_shotlist = api(key, "get", f"{content.pk}/shotlist?platform_post_id={second['id']}").json()
    assert [item["text"] for item in second_shotlist["items"]] == ["Studio"]
    assert (
        api(key, "post", f"{content.pk}/shotlist", {"text": "Ambiguous", "output_format": "short_form"}).status_code
        == 422
    )


def test_script_markdown_edit_preserves_output_heading_identity(key, content, user):
    first = content.platform_posts.get()
    second = add_content_channel(content, first.social_account_id, user)
    path = f"{content.pk}/script"
    first_ids = {"0": str(first.pk), "1": str(second.pk)}
    original = "## Reel\n\nOriginal take\n\n## Reel\n\nSecond take"
    created = api(key, "post", path, {"markdown": original, "output_headings": first_ids})
    assert created.status_code == 201, created.content
    base = created.json()["version"]["id"]
    assert api(key, "get", path).json()["output_headings"] == first_ids

    same = api(key, "post", path, {"markdown": original, "base_version": base})
    assert same.status_code == 200
    edit = {"markdown": "## Reel\n\nSecond take\n\n## New title\n\nOriginal take", "base_version": base}
    assert api(key, "post", path, edit).status_code == 422
    new_ids = {"0": str(second.pk), "1": str(first.pk)}
    edited = api(key, "post", path, {**edit, "output_headings": new_ids})
    assert edited.status_code == 201, edited.content
    assert edited.json()["output_headings"] == new_ids
    assert edited.json()["markdown"].strip() == edit["markdown"]
    historical = api(key, "get", f"{path}?version={edited.json()['version']['id']}")
    assert historical.json()["output_headings"] == new_ids
    saved = TextVersion.objects.get(pk=edited.json()["version"]["id"])
    assert [node["content"][0]["text"] for node in saved.content["content"]] == [
        "Reel",
        "Second take",
        "New title",
        "Original take",
    ]
    removed = api(
        key,
        "post",
        path,
        {"markdown": "Original take", "base_version": edited.json()["version"]["id"], "output_headings": {}},
    )
    assert removed.status_code == 201
    assert removed.json()["output_headings"] == {}
    assert removed.json()["markdown"].strip() == "Original take"


def test_script_markdown_resave_keeps_a_custom_title_matching_the_output_name(key, content, user):
    output = content.platform_posts.get()
    path = f"{content.pk}/script"
    heading_ids = {"0": str(output.pk)}
    original_title = output.output_title
    rename_output(content, output.pk, user, "Starting name")
    created = api(key, "post", path, {"markdown": f"## {original_title}", "output_headings": heading_ids})
    assert created.status_code == 201, created.content

    rename_output(content, output.pk, user, "")
    markdown = f"## {original_title}\n\nNew scene"
    resaved = api(
        key,
        "post",
        path,
        {"markdown": markdown, "base_version": created.json()["version"]["id"], "output_headings": heading_ids},
    )
    assert resaved.status_code == 201, resaved.content

    rename_output(content, output.pk, user, "Later name")
    current = api(key, "get", path).json()
    assert current["markdown"].strip() == markdown
    assert current["output_headings"] == heading_ids


@pytest.mark.parametrize("reorder", [False, True])
def test_script_markdown_preserves_each_identical_heading_title_mode(key, content, user, reorder):
    output = content.platform_posts.get()
    title = output.output_title
    path = f"{content.pk}/script"
    output_id = str(output.pk)
    document = texts.create_document(
        content.pk,
        user,
        content={
            "type": "doc",
            "content": [
                {
                    "type": "heading",
                    "attrs": {"level": 2, "outputId": output_id, "outputLabel": label},
                    "content": [{"type": "text", "text": title}],
                }
                for label in ("", title)
            ],
        },
    )
    base = api(key, "get", path).json()
    assert base["output_headings"] == {"0": output_id, "1": output_id}
    heading_ids = base["output_headings"]
    if reorder:
        heading_ids = {str(index): {"output_id": output_id, "base_index": 1 - index} for index in range(2)}
    updated = api(
        key,
        "post",
        path,
        {
            "markdown": f"## {title}\n\n## {title}\n\nNew scene",
            "output_headings": heading_ids,
            "base_version": base["version"]["id"],
        },
    )
    assert updated.status_code == 201, updated.content
    generated = rename_output(content, output.pk, user, "Later name").output_title
    current = api(key, "get", path).json()["markdown"].strip()
    first, second = (generated, title) if reorder else (title, generated)
    assert current == f"## {first}\n\n## {second}\n\nNew scene"
    assert document.versions.count() == 2


def test_script_markdown_body_edit_retains_default_heading_after_output_rename(key, content, user):
    output = content.platform_posts.get()
    path = f"{content.pk}/script"
    heading_ids = {"0": str(output.pk)}
    response = api(key, "post", path, {"markdown": f"## {output.output_title}", "output_headings": heading_ids})
    assert response.status_code == 201, response.content
    base = response.json()

    renamed = rename_output(content, output.pk, user, "New name")
    response = api(
        key,
        "post",
        path,
        {
            "markdown": base["markdown"].rstrip() + "\n\nNew scene",
            "output_headings": heading_ids,
            "base_version": base["version"]["id"],
        },
    )
    assert response.status_code == 201, response.content
    assert response.json()["markdown"].strip() == f"## {renamed.output_title}\n\nNew scene"


@pytest.mark.parametrize("implicit_heading", [False, True])
def test_script_legacy_markdown_empty_map_only_saves_when_it_removes_a_link(key, content, user, implicit_heading):
    output = content.platform_posts.get()
    title = output.output_title if implicit_heading else "Outline"
    markdown = f"## {title}\n\nScene"
    document = TextDocument.objects.create(post=content, workspace=content.workspace, kind="script")
    normalized, text = normalize_content(markdown=markdown)
    base = TextVersion.objects.create(
        document=document,
        number=1,
        state="final",
        content=normalized,
        text=text,
        created_by=user,
        finalized_at=timezone.now(),
        legacy_output_headings=True,
    )
    path = f"{content.pk}/script"
    assert api(key, "get", path).json()["output_headings"] == ({"0": str(output.pk)} if implicit_heading else {})

    response = api(key, "post", path, {"markdown": markdown, "base_version": str(base.pk), "output_headings": {}})
    assert response.status_code == (201 if implicit_heading else 200), response.content
    assert response.json()["output_headings"] == {}
    assert response.json()["markdown"].strip() == markdown


def test_shotlist_comments_respect_the_keys_channel_scope(key, content, user, workspace):
    allowed = content.platform_posts.get()
    other = create_manual_channel(workspace, "instagram", "Other channel")
    restricted = add_content_channel(content, other.pk, user)
    comments = {}
    for output in (allowed, restricted):
        shotlist.add_item(content, user, "Scene", output_format=str(output.pk))
        version = shotlist.current_version(content, str(output.pk))
        comments[output.pk] = PostComment.objects.create(
            post=content, author=user, body="Notes", shotlist_version=version
        )
    trash_output(restricted, user)
    path = f"{content.pk}/comments"
    visible, hidden = comments[allowed.pk], comments[restricted.pk]
    assert [comment["id"] for comment in api(key, "get", path).json()] == [str(visible.pk)]
    assert api(key, "get", f"{path}/{visible.pk}/version").status_code == 200
    assert api(key, "get", f"{path}/{hidden.pk}/version").status_code == 404
    assert api(key, "post", path, {"body": "Reply", "parent_id": str(hidden.pk)}).status_code == 404
    for parent in (None, str(visible.pk)):
        denied = api(
            key,
            "post",
            path,
            {"body": "Note", "shotlist_version_id": str(hidden.shotlist_version_id), "parent_id": parent},
        )
        assert denied.status_code == 422
        assert denied.json()["detail"] == "Text version not found."
    assert PostComment.objects.filter(post=content).count() == 2


def _concurrent_channel_request(key, method, path, data=None, pid_queue=None):
    try:
        reported = False

        def report_connection(execute, sql, params, many, context):
            nonlocal reported
            if not reported:
                reported = True
                execute("SET lock_timeout = '8s'", None, False, context)
                if pid_queue is not None:
                    pid_queue.put(connection.connection.info.backend_pid)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(report_connection):
            return api(key, method, path, data)
    finally:
        connections.close_all()


def _channel_request_waits_on_lock(pid, future):
    deadline = monotonic() + 5
    while monotonic() < deadline and not future.done():
        with connection.cursor() as cursor:
            cursor.execute("SELECT cardinality(pg_blocking_pids(%s)) > 0", [pid])
            if cursor.fetchone()[0]:
                return True
        Event().wait(0.01)
    return False


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method", ["post", "delete"])
def test_channel_allowlist_is_rechecked_after_concurrent_wider_key(
    workspace, user, channel, org_owner, monkeypatch, method
):
    second = create_manual_channel(workspace, "custom", "Private B")
    third = create_manual_channel(workspace, "youtube", "Allowed C")
    post = create_content(workspace, "Concurrent channels", user, social_account_ids=[channel.pk])
    variant = post.platform_posts.get()
    wide = make_key(workspace, user, accounts=[channel, second, third])
    narrow = make_key(workspace, user, accounts=[channel, third])
    added, release = Event(), Event()
    original = content_routes.add_content_channel

    def pause_wide(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[1] == second.pk:
            added.set()
            assert release.wait(8)
        return result

    monkeypatch.setattr(content_routes, "add_content_channel", pause_wide)
    path = f"{post.pk}/channels" if method == "post" else f"{post.pk}/channels/{variant.pk}"
    payload = {"social_account_id": str(third.pk)} if method == "post" else None
    pids = Queue()
    with ThreadPoolExecutor(max_workers=2) as pool:
        wide_request = pool.submit(
            _concurrent_channel_request, wide, "post", f"{post.pk}/channels", {"social_account_id": str(second.pk)}
        )
        try:
            assert added.wait(8), "Wide request did not add its private channel"
            narrow_request = pool.submit(_concurrent_channel_request, narrow, method, path, payload, pids)
            blocked = _channel_request_waits_on_lock(pids.get(timeout=8), narrow_request)
        finally:
            release.set()
        assert wide_request.result(timeout=10).status_code == 200
        response = narrow_request.result(timeout=10)
    assert blocked, "Narrow request must wait for the parent Post lock"
    assert response.status_code == 404, response.content
    assert str(second.pk) not in response.content.decode()
    assert set(post.platform_posts.values_list("social_account_id", flat=True)) == {channel.pk, second.pk}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method", ["post", "delete"])
def test_channel_response_is_materialized_before_releasing_parent_lock(
    workspace, user, channel, org_owner, monkeypatch, method
):
    second = create_manual_channel(workspace, "custom", "Private B")
    third = create_manual_channel(workspace, "youtube", "Allowed C")
    post = create_content(workspace, "Response isolation", user, social_account_ids=[channel.pk])
    variant = post.platform_posts.get()
    wide = make_key(workspace, user, accounts=[channel, second, third])
    narrow = make_key(workspace, user, accounts=[channel, third])
    serializing, release = Event(), Event()
    original = content_routes._post_to_response

    def pause_response(request, content):
        if request.api_key.pk == narrow.api_key.pk:
            serializing.set()
            assert release.wait(8)
        return original(request, content)

    monkeypatch.setattr(content_routes, "_post_to_response", pause_response)
    path = f"{post.pk}/channels" if method == "post" else f"{post.pk}/channels/{variant.pk}"
    payload = {"social_account_id": str(third.pk)} if method == "post" else None
    pids = Queue()
    with ThreadPoolExecutor(max_workers=2) as pool:
        narrow_request = pool.submit(_concurrent_channel_request, narrow, method, path, payload)
        try:
            assert serializing.wait(8), "Narrow request did not reach response serialization"
            wide_request = pool.submit(
                _concurrent_channel_request,
                wide,
                "post",
                f"{post.pk}/channels",
                {"social_account_id": str(second.pk)},
                pids,
            )
            blocked = _channel_request_waits_on_lock(pids.get(timeout=8), wide_request)
        finally:
            release.set()
        response = narrow_request.result(timeout=10)
        assert wide_request.result(timeout=10).status_code == 200
    assert blocked, "Wider request must wait until the narrow response has been assembled"
    assert response.status_code == 200, response.content
    assert str(second.pk) not in response.content.decode()


def test_version_comment_rest_metadata_and_protected_snapshot(workspace, user, org_owner, content):
    from django.utils import timezone

    from apps.approvals.comments import create_comment

    document = TextDocument.objects.create(post=content, workspace=workspace, kind="script")
    version = TextVersion.objects.create(
        document=document,
        number=1,
        state="final",
        content={
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Exact API version"}]}],
        },
        text="Exact API version",
        created_by=user,
        finalized_at=timezone.now(),
    )
    key = make_key(workspace, user)
    result = api(
        key,
        "post",
        f"{content.pk}/comments",
        {"body": "API version comment", "text_version_id": str(version.pk), "version_revision": 0},
    )
    assert result.status_code == 201
    data = result.json()
    assert data["section"] == "script" and data["version_number"] == 1
    assert data["document_id"] == str(document.pk)
    route = f"{content.pk}/comments/{data['id']}/version"
    assert api(key, "get", route).json() == {"number": 1, "text": "Exact API version"}
    shared = create_comment(content, user, "Public version comment", visibility="external", text_version_id=version.pk)
    WorkspaceMembership.objects.filter(user=user, workspace=workspace).update(workspace_role="client")
    assert api(key, "get", route).status_code == 404
    listed = api(key, "get", f"{content.pk}/comments").json()
    assert [c["id"] for c in listed] == [str(shared.pk)]
    assert api(key, "get", f"{content.pk}/comments/{shared.pk}/version").status_code == 200


def test_pending_content_is_private_even_to_its_authors_key(key, content):
    content.jrc_production.pending_creation = True
    content.jrc_production.save(update_fields=["pending_creation"])
    for path in ("", "/concept", "/shotlist", "/stage", "/captions"):
        assert api(key, "get", f"{content.pk}{path}").status_code == 404
    assert api(key, "post", f"{content.pk}/stage", {"stage": "review", "expected_stage": "idea"}).status_code == 404
