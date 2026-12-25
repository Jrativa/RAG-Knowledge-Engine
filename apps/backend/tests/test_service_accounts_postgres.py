from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import DisposableDatabase
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi.testclient import TestClient
from jwt import PyJWK
from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from test_identity import AUDIENCE, ISSUER, JWKS_URL, mint
from test_identity import key_pair as key_pair
from test_knowledge_bases_postgres import _scope
from test_workspaces_postgres import add_human

from knowledge_engine.identity import routes as identity_routes
from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.main import create_app
from knowledge_engine.service_accounts.credentials import (
    generate_credential,
    resolve_service,
)
from knowledge_engine.service_accounts.models import InvalidServiceCredential
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.authorization import Permission
from knowledge_engine.workspaces.models import WorkspaceForbidden
from knowledge_engine.workspaces.repository import (
    Workspaces,
    require_workspace_action,
    workspace_transaction,
)

pytestmark = [pytest.mark.integration, pytest.mark.service_integration]


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("0004")
    actor = add_human(disposable_database.owner, "preexisting-service-test-owner")
    workspaces = Workspaces(disposable_database.runtime)
    with workspace_transaction(disposable_database.runtime, actor) as conn:
        baseline = conn.scalar(
            text("""
                SELECT id FROM knowledge_engine.create_owned_workspace(
                    'Existing workspace', 'organization'
                )
            """)
        )
    assert isinstance(baseline, UUID)
    disposable_database.upgrade("head")
    stored = workspaces.get(actor, baseline)
    assert (stored.id, stored.name, stored.owner_user_id) == (
        baseline,
        "Existing workspace",
        actor,
    )
    return disposable_database


@pytest.fixture
def api(
    database: DisposableDatabase,
    monkeypatch: pytest.MonkeyPatch,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> Iterator[TestClient]:
    async def fetch_keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", fetch_keys)
    auth = AuthSettings(issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL)
    with TestClient(create_app(database.settings, auth)) as client:
        yield client


def bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def issue_via_api(
    api: TestClient,
    url: str,
    human: dict[str, str],
    scopes: list[str],
    *,
    days: int | None = None,
) -> tuple[UUID, str]:
    body: dict[str, object] = {"scopes": scopes}
    if days is not None:
        body["expires_in_days"] = days
    response = api.post(url, headers=human, json=body)
    if response.status_code != 201:
        pytest.fail(f"API key issuance returned HTTP {response.status_code}")
    payload = response.json()
    secret = payload["api_key"]
    if not isinstance(secret, str) or not secret.startswith("ke_sa_v1_"):
        pytest.fail("API key issuance omitted the versioned bearer credential")
    metadata = payload["key"]
    if {"digest", "api_key"} & metadata.keys():
        pytest.fail("API key metadata exposed protected material")
    assert response.headers["Cache-Control"] == "no-store"
    age = datetime.fromisoformat(metadata["expires_at"]) - datetime.fromisoformat(
        metadata["created_at"]
    )
    assert age == timedelta(days=30 if days is None else days)
    return UUID(metadata["id"]), secret


def test_service_management_and_bearer_scopes(
    api: TestClient,
    database: DisposableDatabase,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner_id = add_human(database.owner, "service-http-owner")
    admin_id = add_human(database.owner, "service-http-admin")
    viewer_id = add_human(database.owner, "service-http-viewer")
    workspace_repository = Workspaces(database.runtime)
    workspace = workspace_repository.create(
        owner_id, "Service workspace", "organization"
    )
    foreign = workspace_repository.create(owner_id, "Foreign workspace", "organization")
    workspace_repository.add_member(owner_id, workspace.id, admin_id, "admin")
    workspace_repository.add_member(owner_id, workspace.id, viewer_id, "viewer")
    owner = bearer(mint(key_pair[0], claims={"sub": "service-http-owner"}))
    admin = bearer(mint(key_pair[0], claims={"sub": "service-http-admin"}))
    viewer = bearer(mint(key_pair[0], claims={"sub": "service-http-viewer"}))
    workspace_url = f"/v1/workspaces/{workspace.id}"
    collection = f"{workspace_url}/service-accounts"
    foreign_collection = f"/v1/workspaces/{foreign.id}/service-accounts"

    assert api.get("/v1/me", headers=owner).json() == {
        "id": str(owner_id),
        "email": None,
        "display_name": None,
    }
    assert api.get(collection, headers=viewer).status_code == 403
    assert api.get(foreign_collection, headers=admin).status_code == 404
    assert (
        api.post(
            collection,
            headers=admin,
            json={
                "name": "Unsupported",
                "allowed_scopes": ["workspace:update"],
            },
        ).status_code
        == 422
    )
    created = api.post(
        collection,
        headers=admin,
        json={
            "name": "Connector",
            "description": "Reads a workspace",
            "allowed_scopes": ["workspace:read", "members:read"],
        },
    )
    assert created.status_code == 201
    account = created.json()
    assert account["created_by"] == str(admin_id)
    assert account["description"] == "Reads a workspace"
    account_path = f"{collection}/{account['id']}"
    key_collection = f"{account_path}/api-keys"
    assert api.get(account_path, headers=owner).status_code == 200
    profile_patch = api.patch(
        account_path, headers=owner, json={"name": "Renamed", "description": None}
    )
    assert profile_patch.status_code == 200
    assert profile_patch.json()["name"] == "Renamed"
    assert profile_patch.json()["description"] is None
    assert (
        api.get(f"{foreign_collection}/{account['id']}", headers=owner).status_code
        == 404
    )
    empty = api.post(
        collection,
        headers=owner,
        json={
            "name": "No capability",
            "allowed_scopes": [],
        },
    )
    assert empty.status_code == 201 and empty.json()["allowed_scopes"] == []
    second_account = empty.json()["id"]
    first_page = api.get(collection, headers=owner, params={"limit": 1}).json()
    second_page = api.get(
        collection,
        headers=owner,
        params={"limit": 1, "after": first_page["next_cursor"]},
    ).json()
    assert [row["id"] for row in first_page["items"] + second_page["items"]] == sorted(
        [account["id"], second_account]
    )
    assert second_page["next_cursor"] is None

    assert (
        api.post(key_collection, headers=owner, json={"scopes": []}).status_code == 422
    )
    assert (
        api.post(
            key_collection,
            headers=owner,
            json={
                "scopes": ["members:read"],
                "expires_in_days": 91,
            },
        ).status_code
        == 422
    )
    assert (
        api.post(
            f"{collection}/{second_account}/api-keys",
            headers=owner,
            json={
                "scopes": ["members:read"],
            },
        ).status_code
        == 403
    )
    roster_key_id, roster_secret = issue_via_api(
        api, key_collection, admin, ["members:read"]
    )
    both_key_id, both_secret = issue_via_api(
        api,
        key_collection,
        owner,
        ["workspace:read", "members:read"],
        days=90,
    )
    roster_only = bearer(roster_secret)
    both = bearer(both_secret)
    assert api.get("/v1/me", headers=roster_only).json() == {
        "type": "service_account",
        "id": account["id"],
        "workspace_id": str(workspace.id),
        "scopes": ["members:read"],
    }
    assert api.get("/v1/me", params={"api_key": both_secret}).status_code == 401
    assert (
        api.get("/v1/me", headers={"Cookie": f"api_key={both_secret}"}).status_code
        == 401
    )
    assert (
        api.get("/v1/me", headers=bearer(generate_credential().raw)).status_code == 401
    )
    public_id, _, _ = roster_secret.partition(".")
    _, _, unrelated_secret = generate_credential().raw.partition(".")
    assert (
        api.get("/v1/me", headers=bearer(f"{public_id}.{unrelated_secret}")).status_code
        == 401
    )
    assert api.get(workspace_url, headers=roster_only).status_code == 403
    assert api.get("/v1/workspaces", headers=roster_only).status_code == 403
    assert api.get(f"{workspace_url}/members", headers=roster_only).status_code == 200
    assert api.get(workspace_url, headers=both).status_code == 200
    response = api.get("/v1/workspaces", headers=both)
    assert [row["id"] for row in response.json()["items"]] == [str(workspace.id)]
    assert api.get(f"/v1/workspaces/{foreign.id}", headers=both).status_code == 404
    assert (
        api.get(f"/v1/workspaces/{foreign.id}/members", headers=both).status_code == 404
    )
    assert (
        api.patch(workspace_url, headers=both, json={"name": "Forbidden"}).status_code
        == 403
    )
    assert api.get(collection, headers=both).status_code == 403
    assert api.get(foreign_collection, headers=both).status_code == 404

    key_page = api.get(key_collection, headers=admin, params={"limit": 1}).json()
    next_key_page = api.get(
        key_collection,
        headers=admin,
        params={"limit": 1, "after": key_page["next_cursor"]},
    ).json()
    assert [row["id"] for row in key_page["items"] + next_key_page["items"]] == sorted(
        [str(roster_key_id), str(both_key_id)]
    )
    for body in (key_page, next_key_page):
        assert all(
            "digest" not in key and "api_key" not in key for key in body["items"]
        )
    assert (
        api.delete(
            f"{collection}/{second_account}/api-keys/{roster_key_id}",
            headers=owner,
        ).status_code
        == 404
    )

    assert (
        api.patch(
            account_path,
            headers=admin,
            json={
                "allowed_scopes": ["workspace:read"],
            },
        ).status_code
        == 200
    )
    assert api.get("/v1/me", headers=roster_only).json()["scopes"] == []
    assert api.get(f"{workspace_url}/members", headers=both).status_code == 403
    assert api.get(workspace_url, headers=both).status_code == 200
    assert (
        api.patch(account_path, headers=owner, json={"status": "suspended"}).status_code
        == 200
    )
    assert api.get("/v1/me", headers=both).status_code == 401
    assert (
        api.post(
            key_collection,
            headers=owner,
            json={
                "scopes": ["workspace:read"],
            },
        ).status_code
        == 409
    )
    assert (
        api.patch(account_path, headers=owner, json={"status": "active"}).status_code
        == 200
    )
    assert api.get("/v1/me", headers=both).status_code == 200
    assert (
        api.delete(f"{key_collection}/{both_key_id}", headers=admin).status_code == 204
    )
    assert (
        api.delete(f"{key_collection}/{both_key_id}", headers=admin).status_code == 204
    )
    assert api.get("/v1/me", headers=both).status_code == 401
    assert api.get("/v1/me", headers=roster_only).status_code == 200

    error = api.post(
        collection,
        headers=owner,
        json={
            "name": "Bad request",
            "allowed_scopes": [],
            both_secret: both_secret,
        },
    )
    assert error.status_code == 422
    captured = capsys.readouterr()
    for destination in (
        error.text,
        api.get("/openapi.json").text,
        captured.err,
        captured.out,
    ):
        if both_secret in destination or roster_secret in destination:
            pytest.fail("Secret appeared outside the issuance response")


def test_database_context_privileges_and_binding(database: DisposableDatabase) -> None:
    owner = add_human(database.owner, "service-db-owner")
    workspaces = Workspaces(database.runtime)
    services = ServiceAccounts(database.runtime)
    bound = workspaces.create(owner, "Bound", "organization")
    foreign = workspaces.create(owner, "Foreign", "organization")
    account = services.create(
        owner, bound.id, "RLS", None, ["workspace:read", "members:read"]
    )
    issued = services.issue(owner, bound.id, account.id, ["workspace:read"], 30)
    principal = resolve_service(database.runtime, issued.api_key)
    assert principal is not None

    insert_empty = text(
        "INSERT INTO knowledge_engine.service_accounts "
        "(workspace_id, name, allowed_scopes) "
        "VALUES (:workspace, 'Denied', ARRAY[]::text[])"
    )
    with pytest.raises(ProgrammingError) as no_context:
        with database.runtime.begin() as conn:
            conn.execute(insert_empty, {"workspace": bound.id})
    assert isinstance(no_context.value.orig, InsufficientPrivilege)
    with pytest.raises(ProgrammingError) as foreign_context:
        with workspace_transaction(database.runtime, owner, foreign.id) as conn:
            conn.execute(insert_empty, {"workspace": bound.id})
    assert isinstance(foreign_context.value.orig, InsufficientPrivilege)

    for statement in (
        "SELECT digest FROM knowledge_engine.service_account_keys",
        "UPDATE knowledge_engine.service_account_keys SET workspace_id = :id",
        "UPDATE knowledge_engine.service_accounts SET created_by = :id",
        "DELETE FROM knowledge_engine.service_account_keys",
        "UPDATE knowledge_engine.service_account_keys SET expires_at = now()",
    ):
        with pytest.raises(ProgrammingError) as denied:
            with workspace_transaction(database.runtime, owner, bound.id) as conn:
                conn.execute(text(statement), {"id": foreign.id})
        assert isinstance(denied.value.orig, InsufficientPrivilege)

    with database.runtime.connect() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM knowledge_engine.service_key_candidate(:id)"
                ),
                {"id": issued.key.id},
            )
            == 1
        )
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM knowledge_engine.service_key_candidate(:id)"
                ),
                {"id": uuid4()},
            )
            == 0
        )
    with database.owner.connect() as conn:
        flags = conn.execute(
            text("""
            SELECT relrowsecurity, relforcerowsecurity FROM pg_class
            WHERE oid IN ('knowledge_engine.service_accounts'::regclass,
                          'knowledge_engine.service_account_keys'::regclass)
        """)
        ).all()
        assert [tuple(row) for row in flags] == [(True, True)] * 2
        assert (
            conn.scalar(
                text("""
            SELECT rolbypassrls FROM pg_roles WHERE rolname = 'ke_runtime'
        """)
            )
            is False
        )

    raw_key = generate_credential()
    with pytest.raises(IntegrityError) as misnested:
        with database.owner.begin() as conn:
            conn.execute(
                text("""
                INSERT INTO knowledge_engine.service_account_keys
                (id, workspace_id, service_account_id, created_by,
                 scopes, digest, expires_at)
                VALUES (:id, :workspace, :account, :actor,
                    ARRAY['workspace:read']::text[],
                    :digest, statement_timestamp() + interval '24 hours')
            """),
                {
                    "id": raw_key.id,
                    "workspace": foreign.id,
                    "account": account.id,
                    "actor": owner,
                    "digest": raw_key.digest,
                },
            )
    assert isinstance(misnested.value.orig, ForeignKeyViolation)

    pooled = create_engine(database.settings.url(), pool_size=1, max_overflow=0)
    workspaces_sql = text("SELECT id FROM knowledge_engine.workspaces")
    roster_sql = text("SELECT workspace_id FROM knowledge_engine.workspace_memberships")
    try:
        with workspace_transaction(pooled, principal, bound.id) as conn:
            backend_pid = conn.scalar(text("SELECT pg_backend_pid()"))
            assert conn.scalars(workspaces_sql).all() == [bound.id]
            assert conn.scalars(roster_sql).all() == []
            assert (
                conn.scalar(
                    text("SELECT count(*) FROM knowledge_engine.service_accounts")
                )
                == 0
            )
            assert (
                conn.scalars(
                    text("SELECT id FROM knowledge_engine.service_account_keys")
                ).all()
                == []
            )
            conn.execute(
                text("SELECT set_config('ke.actor_id', :actor, true)"),
                {"actor": str(owner)},
            )
            assert conn.scalars(workspaces_sql).all() == []
        with pytest.raises(RuntimeError, match="rollback"):
            with workspace_transaction(pooled, principal, foreign.id) as conn:
                assert conn.scalars(workspaces_sql).all() == []
                raise RuntimeError("rollback")
        with pooled.connect() as conn:
            assert conn.scalar(text("SELECT pg_backend_pid()")) == backend_pid
            assert conn.scalars(workspaces_sql).all() == []
            assert (
                conn.scalar(
                    text(
                        "SELECT nullif(current_setting('ke.service_key_id', true), '')"
                    )
                )
                is None
            )
        with workspace_transaction(pooled, owner, foreign.id) as conn:
            assert conn.scalars(workspaces_sql).all() == [foreign.id]
    finally:
        pooled.dispose()


def test_expired_key_and_archived_workspace_return_generic_401(
    api: TestClient, database: DisposableDatabase
) -> None:
    owner = add_human(database.owner, "service-expired-owner")
    workspace = Workspaces(database.runtime).create(owner, "Expiry", "organization")
    services = ServiceAccounts(database.runtime)
    account = services.create(owner, workspace.id, "Expiry", None, ["workspace:read"])
    expired = generate_credential()
    with database.owner.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO knowledge_engine.service_account_keys
                (id, workspace_id, service_account_id, created_by, scopes, digest,
                 created_at, expires_at)
                VALUES (:id, :workspace, :account, :actor,
                    ARRAY['workspace:read']::text[], :digest,
                    statement_timestamp() - interval '48 hours',
                    statement_timestamp() - interval '24 hours')
            """),
            {
                "id": expired.id,
                "workspace": workspace.id,
                "account": account.id,
                "actor": owner,
                "digest": expired.digest,
            },
        )
    invalid = api.get("/v1/me", headers=bearer(expired.raw))
    assert invalid.status_code == 401 and invalid.json() == {"detail": "Unauthorized"}
    assert invalid.headers["WWW-Authenticate"] == "Bearer"

    active = services.issue(owner, workspace.id, account.id, ["workspace:read"], 1)
    assert api.get("/v1/me", headers=bearer(active.api_key)).status_code == 200
    with database.owner.begin() as conn:
        conn.execute(
            text(
                "UPDATE knowledge_engine.workspaces SET status = 'archived' "
                "WHERE id = :id"
            ),
            {"id": workspace.id},
        )
    assert api.get("/v1/me", headers=bearer(active.api_key)).status_code == 401


def test_service_identity_rechecks_revoke_after_authentication(
    api: TestClient, database: DisposableDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_human(database.owner, "service-recheck-owner")
    workspace = Workspaces(database.runtime).create(owner, "Recheck", "organization")
    services = ServiceAccounts(database.runtime)
    account = services.create(owner, workspace.id, "Recheck", None, ["workspace:read"])
    for path in ("/v1/me", f"/v1/workspaces/{workspace.id}"):
        issued = services.issue(owner, workspace.id, account.id, ["workspace:read"], 1)

        def resolve_then_revoke(engine: Engine, raw: str) -> ServicePrincipal | None:
            principal = resolve_service(engine, raw)
            assert principal is not None
            services.revoke(owner, workspace.id, account.id, principal.key_id)
            return principal

        with monkeypatch.context() as patch:
            patch.setattr(identity_routes, "resolve_service", resolve_then_revoke)
            response = api.get(path, headers=bearer(issued.api_key))
            assert response.status_code == 401
            assert response.json() == {"detail": "Unauthorized"}

    issued = services.issue(owner, workspace.id, account.id, ["workspace:read"], 1)
    principal = resolve_service(database.runtime, issued.api_key)
    assert principal is not None
    with workspace_transaction(database.runtime, principal, workspace.id) as conn:
        rows = text("SELECT id FROM knowledge_engine.workspaces")
        assert conn.scalars(rows).all() == [workspace.id]
        services.revoke(owner, workspace.id, account.id, issued.key.id)
        assert conn.scalars(rows).all() == []
    with pytest.raises(InvalidServiceCredential):
        services.live_scopes(principal)

    scoped = services.issue(owner, workspace.id, account.id, ["workspace:read"], 1)

    def resolve_then_reduce(engine: Engine, raw: str) -> ServicePrincipal | None:
        principal = resolve_service(engine, raw)
        assert principal is not None
        services.update(owner, workspace.id, account.id, status=None, allowed_scopes=[])
        return principal

    with monkeypatch.context() as patch:
        patch.setattr(identity_routes, "resolve_service", resolve_then_reduce)
        profile = api.get("/v1/me", headers=bearer(scoped.api_key))
        assert profile.status_code == 200
        assert profile.json()["scopes"] == []
    assert (
        api.get(
            f"/v1/workspaces/{workspace.id}", headers=bearer(scoped.api_key)
        ).status_code
        == 403
    )


def test_concurrent_scope_reduction_prevents_scope_escalation(
    database: DisposableDatabase,
) -> None:
    owner = add_human(database.owner, "service-concurrent-owner")
    workspace = Workspaces(database.runtime).create(owner, "Concurrent", "organization")
    services = ServiceAccounts(database.runtime)
    account = services.create(
        owner, workspace.id, "Concurrent", None, ["workspace:read", "members:read"]
    )
    started = Event()

    def issue() -> None:
        started.set()
        services.issue(owner, workspace.id, account.id, ["members:read"], 1)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with workspace_transaction(database.runtime, owner, workspace.id) as conn:
            require_workspace_action(
                conn, workspace.id, Permission.SERVICE_ACCOUNTS_MANAGE, write=True
            )
            future = pool.submit(issue)
            assert started.wait(timeout=2)
            conn.execute(
                text("""
                    UPDATE knowledge_engine.service_accounts
                    SET allowed_scopes = ARRAY['workspace:read']::text[] WHERE id = :id
                """),
                {"id": account.id},
            )
        with pytest.raises(WorkspaceForbidden, match="ceiling"):
            future.result(timeout=5)
    assert services.list_keys(owner, workspace.id, account.id, None, 10) == []


def _downgrade(database: DisposableDatabase, revision: str) -> None:
    with pytest.MonkeyPatch.context() as env:
        env.setenv("KE_DB_USER", "ke_migrate")
        env.setenv("KE_DB_PASSWORD", database.migration_password.get_secret_value())
        command.downgrade(Config("alembic.ini"), revision)


def test_downgrade_requires_removing_new_service_scopes(
    database: DisposableDatabase,
) -> None:
    scope = _scope(database)
    accounts = ServiceAccounts(database.runtime)
    account = accounts.create(
        scope.owner_id,
        scope.workspace_id,
        "Agent",
        None,
        [
            "knowledge_bases:read",
            "retrieval:query",
            "documents:read",
            "evaluations:read",
        ],
    )
    key = accounts.issue(
        scope.owner_id, scope.workspace_id, account.id, ["documents:read"], 1
    )

    with pytest.raises(ProgrammingError, match="evaluation scopes"):
        _downgrade(database, "0013")
    accounts.update(
        scope.owner_id,
        scope.workspace_id,
        account.id,
        status=None,
        allowed_scopes=["knowledge_bases:read", "retrieval:query", "documents:read"],
    )
    _downgrade(database, "0013")

    with pytest.raises(ProgrammingError, match="document scopes"):
        _downgrade(database, "0012")

    accounts.update(
        scope.owner_id,
        scope.workspace_id,
        account.id,
        status=None,
        allowed_scopes=["knowledge_bases:read", "retrieval:query"],
    )
    with pytest.raises(ProgrammingError, match="document scopes"):
        _downgrade(database, "0012")
    accounts.revoke(scope.owner_id, scope.workspace_id, account.id, key.key.id)
    _downgrade(database, "0012")

    with pytest.raises(ProgrammingError, match="retrieval scopes"):
        _downgrade(database, "0011")
    accounts.update(
        scope.owner_id,
        scope.workspace_id,
        account.id,
        status=None,
        allowed_scopes=[],
    )
    _downgrade(database, "0011")
    database.upgrade("head")
