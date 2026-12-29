from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from conftest import DisposableDatabase
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi.testclient import TestClient
from jwt import PyJWK
from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from test_identity import AUDIENCE, ISSUER, JWKS_URL, mint
from test_identity import key_pair as key_pair
from test_workspaces_postgres import add_human

from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.knowledge_bases.models import IndexingConfig, RetrievalConfig
from knowledge_engine.knowledge_bases.repository import KnowledgeBases
from knowledge_engine.main import create_app
from knowledge_engine.provisioning.operator import issue, register
from knowledge_engine.service_accounts.credentials import resolve_service
from knowledge_engine.service_accounts.models import ServiceScope
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.models import WorkspaceRole
from knowledge_engine.workspaces.repository import Workspaces, workspace_transaction

pytestmark = [pytest.mark.integration, pytest.mark.knowledge_base_integration]
_INDEX = {
    "embedding_model_id": "portable-encoder",
    "embedding_model_revision": "2026-a",
    "embedding_dimensions": 384,
    "chunk_size": 256,
    "chunk_overlap": 32,
}
_INITIAL = {"name": "Guide", "description": "Handbook", "indexing_config": _INDEX}
_CONFIG = IndexingConfig("portable-encoder", "2026-a", 384, 256, 32)


@dataclass(frozen=True, slots=True)
class Scope:
    owner_id: UUID
    owner_subject: str
    workspace_id: UUID

    @property
    def url(self) -> str:
        return f"/v1/workspaces/{self.workspace_id}/knowledge-bases"


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("0006")
    owner = add_human(disposable_database.owner, "before-knowledge-bases")
    workspaces = Workspaces(disposable_database.runtime)
    existing_workspace = workspaces.create(owner, "Existing tenants", "organization")
    services = ServiceAccounts(disposable_database.runtime)
    account = services.create(
        owner, existing_workspace.id, "Existing reader", None, ["workspace:read"]
    )
    key = services.issue(
        owner, existing_workspace.id, account.id, ["workspace:read"], 1
    )
    disposable_database.upgrade("head")
    assert workspaces.get(owner, existing_workspace.id) == existing_workspace
    previous = resolve_service(disposable_database.runtime, key.api_key)
    assert previous is not None and previous.workspace_id == existing_workspace.id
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


def _scope(database: DisposableDatabase) -> Scope:
    subject = f"kb-owner-{uuid4().hex}"
    owner = add_human(database.owner, subject)
    workspace = Workspaces(database.runtime).create(owner, "Tenant", "organization")
    return Scope(owner, subject, workspace.id)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _human(key: RSAPrivateKey, subject: str) -> dict[str, str]:
    return _bearer(mint(key, claims={"sub": subject}))


def _create(api: TestClient, scope: Scope, owner: dict[str, str]) -> str:
    response = api.post(scope.url, headers=owner, json=_INITIAL)
    assert response.status_code == 201, response.text
    return f"{scope.url}/{response.json()['id']}"


@pytest.mark.parametrize("role", ["owner", "admin", "editor", "viewer"])
def test_http_knowledge_base_permissions(
    database: DisposableDatabase,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    role: WorkspaceRole,
) -> None:
    scope = _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    subject = scope.owner_subject
    if role != "owner":
        subject = f"kb-member-{uuid4().hex}"
        user_id = add_human(database.owner, subject)
        Workspaces(database.runtime).add_member(
            scope.owner_id, scope.workspace_id, user_id, role
        )
    actor = _human(key_pair[0], subject)
    url = _create(api, scope, owner)
    for path in (
        "",
        "/indexing-config",
        "/indexing-profiles",
        "/indexing-profiles/1",
        "/retrieval-config",
    ):
        assert api.get(url + path, headers=actor).status_code == 200
    assert api.get(scope.url, headers=actor).status_code == 200
    writable = role != "viewer"
    assert api.post(scope.url, headers=actor, json=_INITIAL).status_code == (
        201 if writable else 403
    )
    status = 200 if writable else 403
    assert api.patch(url, headers=actor, json={"name": "Changed"}).status_code == status
    assert (
        api.put(f"{url}/retrieval-config", headers=actor, json={"top_k": 8}).status_code
        == status
    )
    assert (
        api.put(
            f"{url}/indexing-config",
            headers=actor,
            json={
                **_INDEX,
                "expected_version": 1,
                "embedding_model_revision": "2026-b",
            },
        ).status_code
        == status
    )
    kb = api.get(url, headers=owner).json()
    assert kb["name"] == ("Changed" if writable else "Guide")
    assert kb["current_indexing_version"] == (2 if writable else 1)
    deleted = role in {"owner", "admin"}
    response = api.delete(url, headers=actor)
    assert response.status_code == (204 if deleted else 403)
    if deleted:
        assert not response.content
    assert api.get(url, headers=owner).status_code == (404 if deleted else 200)


def test_cross_tenant_and_machine_requests_do_not_disclose_knowledge_bases(
    database: DisposableDatabase,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    tmp_path: Path,
) -> None:
    first, second = _scope(database), _scope(database)
    first_owner = _human(key_pair[0], first.owner_subject)
    second_owner = _human(key_pair[0], second.owner_subject)
    own = _create(api, first, first_owner)
    foreign = _create(api, second, second_owner)
    foreign_id = foreign.rsplit("/", 1)[1]
    wrong_parent = f"{first.url}/{foreign_id}"
    before = api.get(foreign, headers=second_owner).json()
    assert api.get(own).status_code == 401
    assert api.get(second.url, headers=first_owner).status_code == 404
    for path in ("", "/retrieval-config", "/indexing-config", "/indexing-profiles/1"):
        assert api.get(wrong_parent + path, headers=first_owner).status_code == 404
    assert (
        api.patch(
            wrong_parent, headers=first_owner, json={"name": "Denied"}
        ).status_code
        == 404
    )
    assert api.delete(wrong_parent, headers=first_owner).status_code == 404
    assert api.get(foreign, headers=second_owner).json() == before

    services = ServiceAccounts(database.runtime)
    account = services.create(
        first.owner_id, first.workspace_id, "Reader", None, ["workspace:read"]
    )
    key = services.issue(
        first.owner_id,
        first.workspace_id,
        account.id,
        ["workspace:read"],
        1,
    )
    service = _bearer(key.api_key)
    assert api.get("/v1/me", headers=service).status_code == 200
    assert api.get(first.url, headers=service).status_code == 403
    assert api.get(own, headers=service).status_code == 403
    assert api.get(foreign, headers=service).status_code == 404

    integration = register(database.owner, f"KB integration {uuid4().hex}")
    credential_file = tmp_path / "provisioning.key"
    issue(database.owner, integration, ["workspaces:provision"], 1, credential_file)
    provisioning = _bearer(credential_file.read_text(encoding="ascii").strip())
    assert api.get(own, headers=provisioning).status_code == 401


def test_service_keys_with_write_scope_configure_but_never_delete(
    database: DisposableDatabase,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    first, second = _scope(database), _scope(database)
    foreign = _create(api, second, _human(key_pair[0], second.owner_subject))
    foreign_id = foreign.rsplit("/", 1)[1]
    before = api.get(foreign, headers=_human(key_pair[0], second.owner_subject))
    services = ServiceAccounts(database.runtime)
    account = services.create(
        first.owner_id,
        first.workspace_id,
        "Tenant onboarding",
        None,
        ["knowledge_bases:read", "knowledge_bases:write"],
    )

    def key(*scopes: ServiceScope) -> tuple[UUID, dict[str, str]]:
        issued = services.issue(
            first.owner_id, first.workspace_id, account.id, list(scopes), 1
        )
        return issued.key.id, _bearer(issued.api_key)

    writer_id, writer = key("knowledge_bases:read", "knowledge_bases:write")
    _, reader = key("knowledge_bases:read")
    write_only_id, write_only = key("knowledge_bases:write")

    created = api.post(first.url, headers=writer, json=_INITIAL)
    assert created.status_code == 201, created.text
    own = f"{first.url}/{created.json()['id']}"
    assert (
        api.patch(own, headers=writer, json={"name": "Renamed"}).json()["name"]
        == "Renamed"
    )
    retrieval = api.put(
        f"{own}/retrieval-config",
        headers=writer,
        json={"top_k": 7, "strategy": "hybrid"},
    )
    assert retrieval.status_code == 200, retrieval.text
    assert retrieval.json()["top_k"] == 7
    published = api.put(
        f"{own}/indexing-config",
        headers=writer,
        json={**_INDEX, "chunk_size": 512, "expected_version": 1},
    )
    assert published.status_code == 200, published.text
    assert published.json()["version"] == 2
    assert api.delete(own, headers=writer).status_code == 403

    for denied in (reader, write_only):
        assert api.post(first.url, headers=denied, json=_INITIAL).status_code == 403
    assert api.patch(own, headers=reader, json={"name": "No"}).status_code == 403
    assert (
        api.put(f"{own}/retrieval-config", headers=reader, json={"top_k": 1})
    ).status_code == 403
    assert (
        api.put(
            f"{own}/indexing-config",
            headers=reader,
            json={**_INDEX, "expected_version": 2},
        )
    ).status_code == 403
    assert api.get(own, headers=reader).json()["name"] == "Renamed"

    # Another tenant's workspace and knowledge bases stay invisible.
    assert api.post(second.url, headers=writer, json=_INITIAL).status_code == 404
    for path in (foreign, f"{first.url}/{foreign_id}"):
        assert api.patch(path, headers=writer, json={"name": "X"}).status_code == 404
        assert (
            api.put(f"{path}/retrieval-config", headers=writer, json={"top_k": 1})
        ).status_code == 404
        assert (
            api.put(
                f"{path}/indexing-config",
                headers=writer,
                json={**_INDEX, "expected_version": 1},
            )
        ).status_code == 404
    after = api.get(foreign, headers=_human(key_pair[0], second.owner_subject))
    assert after.json() == before.json()

    # PostgreSQL denies the same writes when the application check is bypassed.
    reader_principal = resolve_service(database.runtime, reader["Authorization"][7:])
    assert reader_principal is not None
    with pytest.raises(DBAPIError, match="Forbidden"):
        with workspace_transaction(
            database.runtime, reader_principal, first.workspace_id
        ) as conn:
            conn.execute(
                text(
                    "SELECT knowledge_engine.create_knowledge_base(:workspace, "
                    "'Bypass', NULL, 10, 'm', 'r', 8, 100, 10, 'characters')"
                ),
                {"workspace": first.workspace_id},
            )
    with workspace_transaction(
        database.runtime, reader_principal, first.workspace_id
    ) as conn:
        renamed = conn.execute(
            text(
                "UPDATE knowledge_engine.knowledge_bases SET name = 'Bypass' "
                "WHERE workspace_id = :workspace"
            ),
            {"workspace": first.workspace_id},
        )
        assert renamed.rowcount == 0
    writer_principal = resolve_service(database.runtime, writer["Authorization"][7:])
    assert writer_principal is not None
    with workspace_transaction(
        database.runtime, writer_principal, first.workspace_id
    ) as conn:
        foreign_rename = conn.execute(
            text(
                "UPDATE knowledge_engine.knowledge_bases SET name = 'Bypass' "
                "WHERE workspace_id = :workspace"
            ),
            {"workspace": second.workspace_id},
        )
        assert foreign_rename.rowcount == 0
        with pytest.raises(DBAPIError, match="Forbidden"):
            conn.execute(
                text(
                    "SELECT knowledge_engine.create_knowledge_base(:workspace, "
                    "'Bypass', NULL, 10, 'm', 'r', 8, 100, 10, 'characters')"
                ),
                {"workspace": second.workspace_id},
            )

    services.revoke(first.owner_id, first.workspace_id, account.id, writer_id)
    assert api.post(first.url, headers=writer, json=_INITIAL).status_code == 401

    from test_service_accounts_postgres import _downgrade

    with pytest.raises(ProgrammingError, match="Remove knowledge_bases:write"):
        _downgrade(database, "0017")
    services.revoke(first.owner_id, first.workspace_id, account.id, write_only_id)
    services.update(
        first.owner_id,
        first.workspace_id,
        account.id,
        status=None,
        allowed_scopes=["knowledge_bases:read"],
    )
    _downgrade(database, "0017")
    database.upgrade("head")


def test_separate_configuration_validation_history_and_deletion(
    database: DisposableDatabase,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    scope = _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    url = _create(api, scope, owner)
    sibling = _create(api, scope, owner)
    first_page = api.get(scope.url, headers=owner, params={"limit": 1}).json()
    last_page = api.get(
        scope.url,
        headers=owner,
        params={
            "limit": 1,
            "after": first_page["next_cursor"],
        },
    ).json()
    assert {row["id"] for page in (first_page, last_page) for row in page["items"]} == {
        url.rsplit("/", 1)[-1],
        sibling.rsplit("/", 1)[-1],
    }
    assert last_page["next_cursor"] is None
    assert api.get(f"{url}/retrieval-config", headers=owner).json() == {
        "top_k": 10,
        "ranking_mode": "dense",
        "strategy": "dense",
        "query_rewrite": "none",
    }
    original = api.get(f"{url}/indexing-config", headers=owner).json()
    assert original["version"] == 1
    assert original["config"] == {**_INDEX, "chunk_unit": "tokens"}
    for invalid in (
        {**_INDEX, "chunk_unit": "words"},
        {**_INDEX, "chunk_overlap": _INDEX["chunk_size"]},
        {**_INDEX, "embedding_dimensions": 65537},
        {**_INDEX, "embedding_model_revision": "   "},
        {**_INDEX, "chunk_size": True},
    ):
        assert (
            api.put(
                f"{url}/indexing-config",
                headers=owner,
                json={**invalid, "expected_version": 1},
            ).status_code
            == 422
        )
    for bad_patch in ({}, {"name": None}, {"workspace_id": str(uuid4())}):
        assert api.patch(url, headers=owner, json=bad_patch).status_code == 422
    assert (
        api.patch(url, headers=owner, json={"description": None}).json()["description"]
        is None
    )
    assert (
        api.put(f"{url}/retrieval-config", headers=owner, json={"top_k": 0}).status_code
        == 422
    )
    assert api.put(
        f"{url}/retrieval-config", headers=owner, json={"top_k": 20}
    ).json() == {
        "top_k": 20,
        "ranking_mode": "dense",
        "strategy": "dense",
        "query_rewrite": "none",
    }
    assert api.get(f"{url}/indexing-config", headers=owner).json() == original
    next_version = {
        **_INDEX,
        "embedding_model_revision": "2026-b",
        "expected_version": 1,
    }
    response = api.put(
        f"{url}/indexing-config",
        headers=owner,
        json={**next_version, "chunk_unit": "characters"},
    )
    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert response.json()["config"]["chunk_unit"] == "characters"
    assert (
        api.put(
            f"{url}/indexing-config",
            headers=owner,
            json=next_version,
        ).status_code
        == 409
    )
    assert api.get(f"{url}/retrieval-config", headers=owner).json() == {
        "top_k": 20,
        "ranking_mode": "dense",
        "strategy": "dense",
        "query_rewrite": "none",
    }
    assert api.get(f"{url}/indexing-profiles/1", headers=owner).json() == original
    first_version_page = api.get(
        f"{url}/indexing-profiles",
        headers=owner,
        params={"limit": 1},
    ).json()
    assert first_version_page == {"items": [original], "next_cursor": 1}
    remaining = api.get(
        f"{url}/indexing-profiles",
        headers=owner,
        params={"limit": 1, "after": 1},
    ).json()
    assert remaining["items"][0]["version"] == 2 and remaining["next_cursor"] is None
    assert api.get(f"{url}/indexing-profiles/999", headers=owner).status_code == 404

    assert api.delete(url, headers=owner).status_code == 204
    assert api.get(sibling, headers=owner).status_code == 200
    with database.owner.connect() as conn:
        assert (
            conn.scalar(
                text("""
            SELECT count(*) FROM knowledge_engine.knowledge_base_indexing_profiles
            WHERE knowledge_base_id = :id
        """),
                {"id": UUID(url.rsplit("/", 1)[-1])},
            )
            == 0
        )


def test_concurrent_publish_has_one_winner(
    database: DisposableDatabase,
    api: TestClient,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    scope = _scope(database)
    owner = _human(key_pair[0], scope.owner_subject)
    url = _create(api, scope, owner)
    ready = Barrier(2)

    def publish(revision: str) -> int:
        ready.wait(timeout=5)
        response = api.put(
            f"{url}/indexing-config",
            headers=owner,
            json={
                **_INDEX,
                "embedding_model_revision": revision,
                "expected_version": 1,
            },
        )
        return int(response.status_code)

    with ThreadPoolExecutor(max_workers=2) as workers:
        requests = [workers.submit(publish, label) for label in ("second", "third")]
        assert sorted(request.result(timeout=10) for request in requests) == [200, 409]
    history = api.get(f"{url}/indexing-profiles", headers=owner).json()
    assert [entry["version"] for entry in history["items"]] == [1, 2]
    assert api.get(url, headers=owner).json()["current_indexing_version"] == 2


def test_database_constraints_and_runtime_isolation(
    database: DisposableDatabase,
) -> None:
    first, second = _scope(database), _scope(database)
    knowledge = KnowledgeBases(database.runtime)
    first_kb = knowledge.create(
        first.owner_id,
        first.workspace_id,
        "Private",
        None,
        _CONFIG,
        RetrievalConfig(10),
    )
    second_kb = knowledge.create(
        second.owner_id,
        second.workspace_id,
        "Foreign",
        None,
        _CONFIG,
        RetrievalConfig(10),
    )
    scoped_ids = text("SELECT id FROM knowledge_engine.knowledge_bases")
    profile_ids = text("""
        SELECT knowledge_base_id FROM knowledge_engine.knowledge_base_indexing_profiles
    """)
    pool = create_engine(
        database.settings.url(), pool_size=1, max_overflow=0, hide_parameters=True
    )
    try:
        with workspace_transaction(pool, first.owner_id, first.workspace_id) as conn:
            pid = conn.scalar(text("SELECT pg_backend_pid()"))
            assert conn.scalars(scoped_ids).all() == [first_kb.id]
            assert conn.scalars(profile_ids).all() == [first_kb.id]
            assert (
                conn.execute(
                    text("""
                UPDATE knowledge_engine.knowledge_bases SET name = 'Denied'
                WHERE id = :id
            """),
                    {"id": second_kb.id},
                ).rowcount
                == 0
            )
        with pool.connect() as conn:
            assert conn.scalar(text("SELECT pg_backend_pid()")) == pid
            assert conn.scalars(scoped_ids).all() == []
            assert conn.scalars(profile_ids).all() == []
    finally:
        pool.dispose()

    for statement in (
        "UPDATE knowledge_engine.knowledge_base_indexing_profiles SET chunk_size = 999",
        "DELETE FROM knowledge_engine.knowledge_base_indexing_profiles",
        "UPDATE knowledge_engine.knowledge_bases SET current_indexing_version = 9",
        "UPDATE knowledge_engine.knowledge_bases SET workspace_id = :workspace",
    ):
        with pytest.raises(ProgrammingError) as denied:
            with workspace_transaction(
                database.runtime, first.owner_id, first.workspace_id
            ) as conn:
                conn.execute(text(statement), {"workspace": second.workspace_id})
        assert isinstance(denied.value.orig, InsufficientPrivilege)
    with pytest.raises(IntegrityError) as missing_profile:
        with database.owner.connect() as conn:
            conn.execute(
                text("""
                INSERT INTO knowledge_engine.knowledge_bases (workspace_id, name)
                VALUES (:workspace, 'Missing initial profile')
            """),
                {"workspace": first.workspace_id},
            )
            conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert isinstance(missing_profile.value.orig, ForeignKeyViolation)
    with pytest.raises(IntegrityError) as cross_profile:
        with database.owner.connect() as conn:
            conn.execute(
                text("""
                INSERT INTO knowledge_engine.knowledge_base_indexing_profiles (
                    workspace_id, knowledge_base_id, version, embedding_model_id,
                    embedding_model_revision, embedding_dimensions,
                    chunk_size, chunk_overlap
                ) VALUES (:workspace, :foreign, 99, 'model', 'revision', 256, 64, 0)
            """),
                {"workspace": first.workspace_id, "foreign": second_kb.id},
            )
    assert isinstance(cross_profile.value.orig, ForeignKeyViolation)
    assert (
        knowledge.get(second.owner_id, second.workspace_id, second_kb.id) == second_kb
    )


def test_downgrade_requires_removing_character_profiles(
    database: DisposableDatabase,
) -> None:
    from test_service_accounts_postgres import _downgrade

    scope = _scope(database)
    bases = KnowledgeBases(database.runtime)
    kb = bases.create(
        scope.owner_id,
        scope.workspace_id,
        "Characters",
        None,
        IndexingConfig("hosted", "2026-a", 8, 400, 40, "characters"),
        RetrievalConfig(5),
    )
    with pytest.raises(ProgrammingError, match="character profiles"):
        _downgrade(database, "0014")
    bases.delete(scope.owner_id, scope.workspace_id, kb.id)
    _downgrade(database, "0014")
    database.upgrade("head")
