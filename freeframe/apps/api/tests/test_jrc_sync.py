import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import IntegrityError

from apps.api.routers.jrc_sync import NAMESPACE, remote_id


@pytest.fixture
def sync_auth(auth_headers, test_user, monkeypatch):
    monkeypatch.setenv("JRC_FF_SYNC_EMAIL", test_user.email)
    test_user.is_superadmin = True
    return auth_headers


def test_sync_rejects_regular_user(client, auth_headers):
    response = client.put(f"/jrc-sync/accounts/{uuid.uuid4()}", json={
        "email": "person@example.com", "name": "Person", "is_active": True,
    }, headers=auth_headers)
    assert response.status_code == 403


def test_sync_rejects_other_admin(client, auth_headers, test_user, monkeypatch):
    test_user.is_superadmin = True
    monkeypatch.setenv("JRC_FF_SYNC_EMAIL", "other@example.com")
    response = client.put(f"/jrc-sync/projects/{uuid.uuid4()}", json={"name": "Project"}, headers=auth_headers)
    assert response.status_code == 403


def test_account_has_stable_id_no_password_or_invite(client, sync_auth, mock_db):
    source_id = uuid.uuid4()
    response = client.put(f"/jrc-sync/accounts/{source_id}", json={
        "email": "person@example.com", "name": "Person", "is_active": True,
    }, headers=sync_auth)
    assert response.status_code == 200
    user = mock_db.add.call_args.args[0]
    assert str(user.id) == response.json()["id"] == str(uuid.uuid5(NAMESPACE, f"account:{source_id}"))
    assert user.password_hash is None
    assert user.invite_token is None
    assert user.is_superadmin is False
    assert user.jrc_managed is True


def test_conflicting_email_cannot_take_over_identity(client, sync_auth, mock_db):
    mock_db.commit.side_effect = IntegrityError("sql", {}, Exception())
    response = client.put(f"/jrc-sync/accounts/{uuid.uuid4()}", json={
        "email": "person@example.com", "name": "Person", "is_active": True,
    }, headers=sync_auth)
    assert response.status_code == 409
    mock_db.rollback.assert_called_once()


@pytest.mark.parametrize("deleted, admin", [(True, False), (False, True)])
def test_deleted_or_privileged_account_is_not_overwritten(client, sync_auth, mock_db, deleted, admin):
    mock_db.first.return_value = MagicMock(deleted_at=object() if deleted else None, is_superadmin=admin)
    response = client.put(f"/jrc-sync/accounts/{uuid.uuid4()}", json={
        "email": "person@example.com", "name": "Person", "is_active": True,
    }, headers=sync_auth)
    assert response.status_code == 409
    mock_db.commit.assert_not_called()


def test_project_private_and_owned_by_service(client, sync_auth, mock_db, test_user):
    source_id = uuid.uuid4()
    response = client.put(f"/jrc-sync/projects/{source_id}", json={"name": "Project"}, headers=sync_auth)
    assert response.status_code == 200
    project, owner = [call.args[0] for call in mock_db.add.call_args_list]
    assert project.id == remote_id("project", source_id)
    assert project.jrc_managed is True
    assert project.is_public is False
    assert project.created_by == owner.user_id == test_user.id
    assert owner.role.value == "owner"
    assert owner.deleted_at is None


def test_deleted_project_is_not_restored(client, sync_auth, mock_db):
    mock_db.first.return_value = MagicMock(deleted_at=object())
    response = client.put(f"/jrc-sync/projects/{uuid.uuid4()}", json={"name": "Project"}, headers=sync_auth)
    assert response.status_code == 409


@pytest.mark.parametrize("email", ["ella-demo@example.invalid", "client@studio.local", "person@example.test"])
def test_account_accepts_local_demo_domains(client, sync_auth, mock_db, email):
    response = client.put(f"/jrc-sync/accounts/{uuid.uuid4()}", json={
        "email": email, "name": "Demo", "is_active": True,
    }, headers=sync_auth)
    assert response.status_code == 200
    assert mock_db.add.call_args.args[0].email == email


@pytest.mark.parametrize("email", [
    "no-at-sign", "@example.com", "person@", "pers on@example.com", "a\n@b.cz", "a\t@b.cz",
    "a@b@c.cz", "a,b@c.cz", "a;b@c.cz", "<a@b.cz>", '"a"@b.cz',
])
def test_account_rejects_malformed_email(client, sync_auth, mock_db, email):
    response = client.put(f"/jrc-sync/accounts/{uuid.uuid4()}", json={
        "email": email, "name": "Person", "is_active": True,
    }, headers=sync_auth)
    assert response.status_code == 422
    mock_db.commit.assert_not_called()


def test_account_email_is_lowercased(client, sync_auth, mock_db):
    response = client.put(f"/jrc-sync/accounts/{uuid.uuid4()}", json={
        "email": "Ella@Example.INVALID", "name": "Ella", "is_active": True,
    }, headers=sync_auth)
    assert response.status_code == 200
    assert mock_db.add.call_args.args[0].email == "ella@example.invalid"


def test_email_conflict_is_case_insensitive(client, sync_auth, mock_db):
    # First lookup: managed identity does not exist; second: another account owns the e-mail.
    mock_db.first.side_effect = [None, MagicMock()]
    response = client.put(f"/jrc-sync/accounts/{uuid.uuid4()}", json={
        "email": "PERSON@example.com", "name": "Person", "is_active": True,
    }, headers=sync_auth)
    assert response.status_code == 409
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_called()


def test_service_account_email_match_ignores_case(client, auth_headers, test_user, mock_db, monkeypatch):
    test_user.is_superadmin = True
    monkeypatch.setenv("JRC_FF_SYNC_EMAIL", test_user.email.upper())
    response = client.put(f"/jrc-sync/projects/{uuid.uuid4()}", json={"name": "Project"}, headers=auth_headers)
    assert response.status_code == 200


def test_deactivate_missing_account_does_not_create_it(client, sync_auth, mock_db):
    source_id = uuid.uuid4()
    response = client.post(f"/jrc-sync/accounts/{source_id}/deactivate", headers=sync_auth)
    assert response.status_code == 200
    assert response.json() == {"id": str(remote_id("account", source_id)), "found": False}
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_called()


def test_deactivate_existing_account(client, sync_auth, mock_db):
    from apps.api.models.user import UserStatus

    managed = MagicMock(deleted_at=None, is_superadmin=False, status=UserStatus.active, token_version=3)
    mock_db.first.return_value = managed
    response = client.post(f"/jrc-sync/accounts/{uuid.uuid4()}/deactivate", headers=sync_auth)
    assert response.status_code == 200 and response.json()["found"] is True
    assert managed.status == UserStatus.deactivated
    assert managed.token_version == 4
    mock_db.commit.assert_called_once()


def test_deactivate_refuses_privileged_account(client, sync_auth, mock_db):
    mock_db.first.return_value = MagicMock(deleted_at=None, is_superadmin=True)
    response = client.post(f"/jrc-sync/accounts/{uuid.uuid4()}/deactivate", headers=sync_auth)
    assert response.status_code == 409
    mock_db.commit.assert_not_called()


def test_deactivate_rejects_regular_user(client, auth_headers, mock_db):
    response = client.post(f"/jrc-sync/accounts/{uuid.uuid4()}/deactivate", headers=auth_headers)
    assert response.status_code == 403
    mock_db.commit.assert_not_called()


@pytest.mark.parametrize("email", [
    "a\u200b@b.cz", "a\u202e@b.cz", "a\u0085@b.cz", "a\ud800@b.cz", "a\x00@b.cz",
    "a\\b@c.cz", "a@-b.cz", "a@b..cz", "a@b/c.cz", "a..b@c.cz", "İ" * 126 + "@b.cz",
])
def test_unicode_and_lowercase_expansion_cannot_bypass_email_validation(email):
    from pydantic import ValidationError
    from apps.api.routers.jrc_sync import AccountRequest

    with pytest.raises(ValidationError):
        AccountRequest(email=email, name="Demo", is_active=True)


def test_unicode_email_still_supported():
    from apps.api.routers.jrc_sync import AccountRequest

    assert AccountRequest(email="Žofie@Příklad.cz", name="Demo", is_active=True).email == "žofie@příklad.cz"


def test_sync_block_revokes_session_without_reviving_old_version_on_unblock(client, sync_auth, mock_db):
    from apps.api.models.user import User, UserStatus

    source_id = uuid.uuid4()
    managed = User(id=remote_id("account", source_id), jrc_managed=True, is_superadmin=False,
                   token_version=7, email="person@example.com", name="Person", status=UserStatus.active)
    for active, expected_version in [(False, 8), (False, 8), (True, 8)]:
        mock_db.first.side_effect = [managed, None]
        response = client.put(f"/jrc-sync/accounts/{source_id}", json={
            "email": "person@example.com", "name": "Person", "is_active": active,
        }, headers=sync_auth)
        assert response.status_code == 200
        assert managed.token_version == expected_version
        assert managed.password_hash is None and managed.invite_token is None


# ---- P2-B02 R2: queued sign-out revocation by the service account --------------------------

def test_revoke_sessions_rejects_regular_user(client, auth_headers, mock_db):
    response = client.post(f"/jrc-sync/accounts/{uuid.uuid4()}/revoke-sessions", headers=auth_headers)
    assert response.status_code == 403
    mock_db.commit.assert_not_called()


@pytest.mark.parametrize("account", [
    None,
    MagicMock(deleted_at=object(), is_superadmin=False, jrc_managed=True),
    MagicMock(deleted_at=None, is_superadmin=True, jrc_managed=True),
    MagicMock(deleted_at=None, is_superadmin=False, jrc_managed=False),
])
def test_revoke_sessions_skips_missing_deleted_privileged_or_local(client, sync_auth, mock_db, account):
    mock_db.first.return_value = account
    source_id = uuid.uuid4()
    response = client.post(f"/jrc-sync/accounts/{source_id}/revoke-sessions", headers=sync_auth)
    assert response.status_code == 200
    assert response.json() == {"id": str(remote_id("account", source_id)), "found": False}
    mock_db.update.assert_not_called()
    mock_db.commit.assert_not_called()


def test_revoke_sessions_increments_token_version_in_sql(client, sync_auth, mock_db):
    mock_db.first.return_value = MagicMock(deleted_at=None, is_superadmin=False, jrc_managed=True)
    response = client.post(f"/jrc-sync/accounts/{uuid.uuid4()}/revoke-sessions", headers=sync_auth)
    assert response.status_code == 200 and response.json()["found"] is True
    mock_db.update.assert_called_once()
    mock_db.commit.assert_called_once()


def test_revoke_sessions_really_invalidates_tokens(client, real_db, monkeypatch):
    from apps.api.database import get_db
    from apps.api.main import app
    from apps.api.models.user import User, UserStatus
    from apps.api.services.auth_service import create_access_token

    source_id = uuid.uuid4()
    managed = User(id=remote_id("account", source_id), email=f"m-{uuid.uuid4()}@example.com", name="Managed",
                   status=UserStatus.active, jrc_managed=True, token_version=1)
    service = User(id=uuid.uuid4(), email=f"svc-{uuid.uuid4()}@example.com", name="Service",
                   status=UserStatus.active, is_superadmin=True, token_version=1)
    real_db.add_all([managed, service])
    real_db.flush()
    monkeypatch.setenv("JRC_FF_SYNC_EMAIL", service.email)
    managed_id = managed.id
    app.dependency_overrides[get_db] = lambda: real_db
    old = {"Authorization": f"Bearer {create_access_token(str(managed_id), token_version=1)}"}
    assert client.get("/auth/me", headers=old).status_code == 200
    token = create_access_token(str(service.id), token_version=1)
    response = client.post(f"/jrc-sync/accounts/{source_id}/revoke-sessions",
                           headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200 and response.json()["found"] is True
    real_db.expire_all()
    assert real_db.get(User, managed_id).token_version == 2
    assert client.get("/auth/me", headers=old).status_code == 401


def test_retire_version_requires_the_jr_service_account(client, auth_headers, mock_db):
    response = client.delete(f"/jrc-sync/assets/{uuid.uuid4()}/versions/{uuid.uuid4()}", headers=auth_headers)
    assert response.status_code == 403
    mock_db.commit.assert_not_called()


def test_retire_version_uses_normal_retention_and_is_idempotent(client, sync_auth, mock_db):
    version = MagicMock(deleted_at=None)
    mock_db.join.return_value = mock_db
    mock_db.with_for_update.return_value = mock_db
    mock_db.first.side_effect = [MagicMock(), version, MagicMock(), version]
    path = f"/jrc-sync/assets/{uuid.uuid4()}/versions/{uuid.uuid4()}"
    assert client.delete(path, headers=sync_auth).status_code == 204
    retired_at = version.deleted_at
    assert retired_at is not None
    assert client.delete(path, headers=sync_auth).status_code == 204
    assert version.deleted_at == retired_at
    mock_db.commit.assert_called_once()
    mock_db.delete.assert_not_called()
