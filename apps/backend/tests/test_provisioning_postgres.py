import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from stat import S_IMODE
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from conftest import DisposableDatabase
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from test_workspaces_postgres import add_human

from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.main import create_app
from knowledge_engine.provisioning.credentials import (
    ProvisioningCredential,
    generate_provisioning_credential,
    verify_provisioning_credential,
)
from knowledge_engine.provisioning.operator import issue, register, revoke, suspend
from knowledge_engine.provisioning.repository import Provisioning
from knowledge_engine.service_accounts.credentials import (
    generate_credential,
    resolve_service,
)
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.repository import Workspaces, workspace_transaction

pytestmark = [pytest.mark.integration, pytest.mark.provisioning_integration]
_ROUTE = "/v1/admin/provisioned-workspaces"


def _bearer(credential: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {credential}"}


def _client(database: DisposableDatabase) -> TestClient:
    return TestClient(
        create_app(
            database.settings,
            AuthSettings(
                issuer=None,
                audience=None,
                jwks_url=None,
                jwks_ca_file=None,
                allow_jit=False,
            ),
        )
    )


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("0005")
    actor = add_human(disposable_database.owner, "before-provisioning")
    previous_key = generate_credential()
    with workspace_transaction(disposable_database.runtime, actor) as conn:
        before = conn.scalar(
            text("""
                SELECT id FROM knowledge_engine.create_owned_workspace(
                    'Old workspace', 'organization'
                )
            """)
        )
    assert isinstance(before, UUID)
    with workspace_transaction(disposable_database.runtime, actor, before) as conn:
        account = conn.scalar(
            text("""
                INSERT INTO knowledge_engine.service_accounts
                    (workspace_id, name, allowed_scopes)
                VALUES (:workspace, 'Old connector', ARRAY['workspace:read'])
                RETURNING id
            """),
            {"workspace": before},
        )
        conn.execute(
            text("""
                INSERT INTO knowledge_engine.service_account_keys
                    (id, workspace_id, service_account_id, scopes, digest, expires_at)
                VALUES (:id, :workspace, :account, ARRAY['workspace:read'], :digest,
                    statement_timestamp() + interval '24 hours')
            """),
            {
                "id": previous_key.id,
                "workspace": before,
                "account": account,
                "digest": previous_key.digest,
            },
        )
    disposable_database.upgrade("head")
    assert (
        Workspaces(disposable_database.runtime).get(actor, before).owner_user_id
        == actor
    )
    principal = resolve_service(disposable_database.runtime, previous_key.raw)
    assert principal is not None and principal.id == account
    preserved = ServiceAccounts(disposable_database.runtime).list_keys(
        actor, before, principal.id, None, 10
    )
    assert [key.created_by for key in preserved] == [actor]
    return disposable_database


def _issue(
    database: DisposableDatabase,
    integration: UUID,
    path: Path,
    scopes: list[str] | None = None,
) -> tuple[UUID, str]:
    credential_id = issue(
        database.owner,
        integration,
        scopes or ["workspaces:provision", "bootstrap_keys:manage"],
        30,
        path,
    )
    assert S_IMODE(path.stat().st_mode) == 0o600
    return credential_id, path.read_text().strip()


def test_http_provision_and_bootstrap_lifecycle(
    database: DisposableDatabase, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    admin_id = add_human(database.owner, "provision-http-admin")
    alpha = register(database.owner, "HTTP integration alpha")
    beta = register(database.owner, "HTTP integration beta")
    credential_id, credential = _issue(database, alpha, tmp_path / "alpha.key")
    _, other_credential = _issue(
        database, beta, tmp_path / "beta.key", ["workspaces:provision"]
    )
    payload = {
        "name": "  External team  ",
        "initial_admin_user_id": str(admin_id),
        "service_account": {
            "name": "Connector",
            "allowed_scopes": ["workspace:read", "members:read"],
        },
    }
    bound = f"{_ROUTE}/customer-42"
    keys = f"{bound}/bootstrap-keys"
    with _client(database) as client:
        response = client.put(bound, headers=_bearer(credential), json=payload)
        assert response.status_code == 201, response.text
        created = response.json()
        assert set(created) == {"external_ref", "workspace_id", "service_account_id"}
        replay = {
            **payload,
            "name": "External team",
            "service_account": {
                "name": "Connector",
                "description": None,
                "allowed_scopes": ["members:read", "workspace:read"],
            },
        }
        response = client.put(bound, headers=_bearer(credential), json=replay)
        assert response.status_code == 200 and response.json() == created
        assert (
            client.put(
                bound, headers=_bearer(credential), json={**payload, "name": "Changed"}
            ).status_code
            == 409
        )
        invalid_ref = f"{_ROUTE}/invalid-admin"
        assert (
            client.put(
                invalid_ref,
                headers=_bearer(credential),
                json={
                    **payload,
                    "initial_admin_user_id": str(uuid4()),
                },
            ).status_code
            == 422
        )
        assert (
            client.get(
                f"{invalid_ref}/bootstrap-keys", headers=_bearer(credential)
            ).status_code
            == 404
        )
        other = client.put(bound, headers=_bearer(other_credential), json=payload)
        assert other.status_code == 201
        assert other.json()["workspace_id"] != created["workspace_id"]
        assert client.get(keys, headers=_bearer(other_credential)).status_code == 403

        ws, account = UUID(created["workspace_id"]), UUID(created["service_account_id"])
        workspace = Workspaces(database.runtime).get(admin_id, ws)
        assert (
            workspace.owner_user_id is None and workspace.owner_integration_id == alpha
        )
        assert [
            member.role
            for member in Workspaces(database.runtime).list_members(
                admin_id, ws, None, 10
            )
        ] == ["admin"]
        service_accounts = ServiceAccounts(database.runtime)
        designated = service_accounts.get(admin_id, ws, account)
        assert (
            designated.created_by is None
            and designated.created_by_integration_id == alpha
        )
        human_issued = service_accounts.issue(
            admin_id, ws, account, ["workspace:read"], 1
        )
        assert client.get("/v1/me", headers=_bearer(credential)).status_code == 401
        assert (
            client.put(
                bound, headers=_bearer(human_issued.api_key), json=payload
            ).status_code
            == 401
        )
        assert client.get(keys, headers=_bearer(credential)).json()["items"] == []
        assert (
            client.delete(
                f"{keys}/{human_issued.key.id}", headers=_bearer(credential)
            ).status_code
            == 404
        )

        issued = client.post(
            keys, headers=_bearer(credential), json={"scopes": ["workspace:read"]}
        )
        if issued.status_code != 201:
            pytest.fail(f"Bootstrap key issuance returned HTTP {issued.status_code}")
        assert issued.headers["Cache-Control"] == "no-store"
        body = issued.json()
        secret = body["api_key"]
        key_id = body["key"]["id"]
        assert body["key"]["created_by_integration_id"] == str(alpha)
        assert body["key"]["created_by"] is None
        listing = client.get(keys, headers=_bearer(credential))
        assert [key["id"] for key in listing.json()["items"]] == [key_id]
        if secret in listing.text or "digest" in listing.json()["items"][0]:
            pytest.fail("Key listing exposed protected material")
        assert (
            client.get(f"/v1/workspaces/{ws}", headers=_bearer(secret)).status_code
            == 200
        )
        assert (
            client.get(
                f"/v1/workspaces/{ws}/members", headers=_bearer(secret)
            ).status_code
            == 403
        )

        _, overlapping = _issue(database, alpha, tmp_path / "alpha-replacement.key")
        assert (
            client.put(bound, headers=_bearer(overlapping), json=payload).status_code
            == 200
        )
        revoke(database.owner, alpha, credential_id)
        assert client.get(keys, headers=_bearer(credential)).status_code == 401
        assert client.get("/v1/me", headers=_bearer(secret)).status_code == 200
        for _ in range(2):
            assert (
                client.delete(
                    f"{keys}/{key_id}", headers=_bearer(overlapping)
                ).status_code
                == 204
            )
        assert client.get("/v1/me", headers=_bearer(secret)).status_code == 401
        suspend(database.owner, alpha)
        assert client.get(keys, headers=_bearer(overlapping)).status_code == 401
        assert (
            client.get("/v1/me", headers=_bearer(human_issued.api_key)).status_code
            == 200
        )
        captured = capsys.readouterr()
        audit_events = [
            parsed["security_event"]
            for line in captured.err.splitlines()
            if line.startswith("{")
            and (parsed := json.loads(line)).get("security_event")
        ]
        assert {
            "operation": "provision_workspace",
            "outcome": "201",
            "credential_id": str(credential_id),
            "workspace_id": str(ws),
        } in audit_events
        assert {
            "operation": "issue_bootstrap_key",
            "outcome": "201",
            "credential_id": str(credential_id),
            "workspace_id": str(ws),
        } in audit_events
        assert "customer-42" not in captured.err
        for text_output in (
            captured.out,
            captured.err,
            client.get("/openapi.json").text,
        ):
            if any(raw in text_output for raw in (credential, overlapping, secret)):
                pytest.fail("A bearer secret appeared outside its issuance channel")


def test_replay_race_and_sql_rechecks(
    database: DisposableDatabase, tmp_path: Path
) -> None:
    integration_id = register(database.owner, "Concurrent integration")
    credential_id, bearer = _issue(database, integration_id, tmp_path / "proof.key")
    with pytest.raises(FileExistsError):
        issue(
            database.owner,
            integration_id,
            ["workspaces:provision"],
            1,
            tmp_path / "proof.key",
        )
    credential = verify_provisioning_credential(database.runtime, bearer)
    assert credential is not None
    repository = Provisioning(database.runtime)
    ready = Barrier(3)

    def put() -> tuple[UUID, bool]:
        ready.wait(timeout=5)
        workspace, replayed = repository.put(
            credential,
            "concurrent",
            name="Concurrent",
            initial_admin_user_id=None,
            account_name="Machine",
            account_description=None,
            account_scopes=[],
        )
        return workspace.workspace_id, replayed

    with ThreadPoolExecutor(max_workers=3) as workers:
        futures = [workers.submit(put) for _ in range(3)]
        outcomes = [future.result(timeout=10) for future in futures]
    assert len({key for key, _ in outcomes}) == 1
    assert sorted(replayed for _, replayed in outcomes) == [False, True, True]

    with database.runtime.connect() as conn:
        digest = conn.scalar(
            text("SELECT digest FROM knowledge_engine.provisioning_candidate(:id)"),
            {"id": credential_id},
        )
    with pytest.raises(DBAPIError) as forged:
        repository.keys(
            ProvisioningCredential(credential_id, digest), "concurrent", None, 1
        )
    assert getattr(forged.value.orig, "sqlstate", None) == "KE401"
    revoke(database.owner, integration_id, credential_id)
    with pytest.raises(DBAPIError) as stale:
        repository.keys(credential, "concurrent", None, 1)
    assert getattr(stale.value.orig, "sqlstate", None) == "KE401"


def test_invalid_second_step_rolls_back_and_expired_proof_fails(
    database: DisposableDatabase, tmp_path: Path
) -> None:
    integration = register(database.owner, "Atomic workspace")
    _, bearer = _issue(database, integration, tmp_path / "atomic.key")
    verified = verify_provisioning_credential(database.runtime, bearer)
    assert verified is not None
    with pytest.raises(IntegrityError):
        Provisioning(database.runtime).put(
            verified,
            "atomic",
            name="No partial workspace",
            initial_admin_user_id=None,
            account_name="",
            account_description=None,
            account_scopes=["workspace:read"],
        )
    with database.owner.begin() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM knowledge_engine.workspaces "
                    "WHERE name = :name"
                ),
                {"name": "No partial workspace"},
            )
            == 0
        )
        expired = generate_provisioning_credential()
        conn.execute(
            text("""
                INSERT INTO knowledge_engine.provisioning_credentials
                    (id, integration_id, digest, scopes, created_at, expires_at)
                VALUES (:id, :integration, :digest, ARRAY['workspaces:provision'],
                    statement_timestamp() - interval '48 hours',
                    statement_timestamp() - interval '24 hours')
            """),
            {"id": expired.id, "integration": integration, "digest": expired.digest},
        )
    assert verify_provisioning_credential(database.runtime, expired.raw) is None


def test_database_grants_and_owner_invariants(
    database: DisposableDatabase,
    tmp_path: Path,
) -> None:
    operator = register(database.owner, "DB integration")
    _, bearer = _issue(database, operator, tmp_path / "db.key")
    verified = verify_provisioning_credential(database.runtime, bearer)
    assert verified is not None
    workspace, _ = Provisioning(database.runtime).put(
        verified,
        "owned",
        name="Owned",
        initial_admin_user_id=None,
        account_name="Machine",
        account_description=None,
        account_scopes=[],
    )
    human = add_human(database.owner, "must-not-own-integration-workspace")
    for target in (
        "provisioning_credentials",
        "provisioning_integrations",
        "provisioned_workspaces",
    ):
        with pytest.raises(ProgrammingError):
            with database.runtime.connect() as conn:
                conn.execute(text(f"SELECT * FROM knowledge_engine.{target}"))
    with pytest.raises(IntegrityError):
        with database.owner.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO knowledge_engine.workspace_memberships
                        (workspace_id, workspace_type, user_id, role)
                    VALUES (:workspace, 'organization', :human, 'owner')
                """),
                {"workspace": workspace.workspace_id, "human": human},
            )
    with pytest.raises(IntegrityError):
        with database.owner.begin() as conn:
            conn.execute(
                text("""
                    UPDATE knowledge_engine.workspaces SET owner_user_id = :human
                    WHERE id = :workspace
                """),
                {"workspace": workspace.workspace_id, "human": human},
            )
