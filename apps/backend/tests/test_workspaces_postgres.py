from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Barrier
from typing import cast
from uuid import UUID, uuid4

import pytest
from conftest import DisposableDatabase
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi.testclient import TestClient
from jwt import PyJWK
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
    UniqueViolation,
)
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from test_identity import AUDIENCE, ISSUER, JWKS_URL, mint
from test_identity import key_pair as key_pair

from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.principal import VerifiedHuman
from knowledge_engine.identity.repository import resolve_human
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.main import create_app
from knowledge_engine.workspaces.authorization import (
    Permission,
    has_permission,
    permits_membership_change,
)
from knowledge_engine.workspaces.models import WorkspaceConflict, WorkspaceForbidden
from knowledge_engine.workspaces.repository import Workspaces, workspace_transaction

pytestmark = [pytest.mark.integration, pytest.mark.workspace_integration]


def add_human(owner: Engine, subject: str) -> UUID:
    with owner.begin() as conn:
        user_id = conn.scalar(
            text(
                """
                INSERT INTO knowledge_engine.users (issuer, subject)
                VALUES (:issuer, :subject) RETURNING id
                """
            ),
            {"issuer": ISSUER, "subject": subject},
        )
    assert isinstance(user_id, UUID)
    return user_id


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("0002")
    baseline = add_human(disposable_database.owner, "preexisting-human")
    disposable_database.upgrade("head")
    identity = resolve_human(
        disposable_database.runtime,
        VerifiedHuman(ISSUER, "preexisting-human"),
        allow_jit=False,
    )
    assert identity is not None and identity.id == baseline
    return disposable_database


def suspend(owner: Engine, user_id: UUID) -> None:
    with owner.begin() as conn:
        conn.execute(
            text(
                "UPDATE knowledge_engine.users SET status = 'suspended' WHERE id = :id"
            ),
            {"id": user_id},
        )


@pytest.fixture
def api(
    database: DisposableDatabase,
    monkeypatch: pytest.MonkeyPatch,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> Iterator[TestClient]:
    async def fetch_keys(_cache: JwksCache) -> dict[str, PyJWK]:
        return {"current": key_pair[1]}

    monkeypatch.setattr(JwksCache, "_fetch_keys", fetch_keys)
    auth = AuthSettings(
        issuer=ISSUER, audience=AUDIENCE, jwks_url=JWKS_URL, allow_jit=False
    )
    with TestClient(create_app(database.settings, auth)) as client:
        yield client


def test_workspace_api_roles_and_cross_workspace_masking(
    api: TestClient, database: DisposableDatabase, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> None:
    users = {
        role: add_human(database.owner, f"api-{role}")
        for role in ("owner", "admin", "editor", "viewer", "outsider", "new")
    }
    headers = {
        role: {
            "Authorization": "Bearer "
            + mint(key_pair[0], claims={"sub": f"api-{role}"})
        }
        for role in users
    }
    create = api.post(
        "/v1/workspaces",
        headers=headers["owner"],
        json={"name": " Identity team ", "type": "organization"},
    )
    assert create.status_code == 201, create.text
    workspace = create.json()
    assert workspace["name"] == "Identity team"
    assert workspace["owner_user_id"] == str(users["owner"])
    assert workspace["created_at"].endswith("Z")
    root = f"/v1/workspaces/{workspace['id']}"
    roster = f"{root}/members"
    first_roster = api.get(roster, headers=headers["owner"])
    assert [row["role"] for row in first_roster.json()["items"]] == ["owner"]

    assert api.get(root).status_code == 401
    assert api.get(root, headers=headers["outsider"]).status_code == 404
    assert api.get(roster, headers=headers["outsider"]).status_code == 404
    assert (
        api.patch(root, headers=headers["outsider"], json={"name": "x"}).status_code
        == 404
    )
    assert api.get("/v1/workspaces", headers=headers["outsider"]).json()["items"] == []
    assert (
        api.post(
            "/v1/workspaces",
            headers={**headers["owner"], "Content-Type": "application/json"},
            content=b'{"name":"a\\u0000b","type":"organization"}',
        ).status_code
        == 422
    )
    assert (
        api.post(
            "/v1/workspaces",
            headers={**headers["owner"], "Content-Type": "application/json"},
            content=b'{"name":"\\ud800","type":"organization"}',
        ).status_code
        == 422
    )
    assert (
        api.post(
            "/v1/workspaces",
            headers={**headers["owner"], "Content-Type": "application/json"},
            content=b'{"name":"test","type":"organization","\\ud800":"unexpected"}',
        ).status_code
        == 422
    )
    assert (
        api.patch(
            root,
            headers=headers["owner"],
            json={"name": "x", "type": "personal"},
        ).status_code
        == 422
    )
    assert (
        api.get(
            "/v1/workspaces", headers=headers["owner"], params={"limit": 101}
        ).status_code
        == 422
    )

    for role in ("admin", "editor", "viewer"):
        response = api.post(
            roster,
            headers=headers["owner"],
            json={"user_id": str(users[role]), "role": role},
        )
        assert response.status_code == 201, response.text
        assert response.json()["role"] == role
        assert api.get(root, headers=headers[role]).status_code == 200
        assert len(api.get(roster, headers=headers[role]).json()["items"]) >= 2
    for role in ("editor", "viewer"):
        assert (
            api.patch(root, headers=headers[role], json={"name": "blocked"}).status_code
            == 403
        )
        assert (
            api.patch(
                f"{roster}/{users['admin']}",
                headers=headers[role],
                json={"role": "viewer"},
            ).status_code
            == 403
        )
        assert (
            api.delete(f"{roster}/{users['admin']}", headers=headers[role]).status_code
            == 403
        )
        assert (
            api.post(
                f"{root}/transfer-ownership",
                headers=headers[role],
                json={"user_id": str(users["admin"])},
            ).status_code
            == 403
        )

        assert (
            api.post(
                roster,
                headers=headers[role],
                json={"user_id": str(users["new"]), "role": "viewer"},
            ).status_code
            == 403
        )

    assert (
        api.patch(
            root, headers=headers["owner"], json={"name": "Owner rename"}
        ).status_code
        == 200
    )
    assert (
        api.patch(root, headers=headers["admin"], json={"name": "Renamed"}).status_code
        == 200
    )
    assert (
        api.post(
            roster,
            headers=headers["admin"],
            json={"user_id": str(users["new"]), "role": "admin"},
        ).status_code
        == 403
    )
    assert (
        api.patch(
            f"{roster}/{users['admin']}",
            headers=headers["admin"],
            json={"role": "viewer"},
        ).status_code
        == 403
    )
    for target_id in (users["viewer"], uuid4()):
        forbidden_body = {"user_id": str(target_id), "role": "admin"}
        add = api.post(roster, headers=headers["admin"], json=forbidden_body)
        edit = api.patch(
            f"{roster}/{target_id}", headers=headers["admin"], json={"role": "admin"}
        )
        assert add.status_code == edit.status_code == 403
        assert (
            add.json()
            == edit.json()
            == {"detail": "Insufficient workspace permissions"}
        )
    assert (
        api.delete(f"{roster}/{users['owner']}", headers=headers["admin"]).status_code
        == 403
    )
    assert (
        api.delete(f"{roster}/{users['owner']}", headers=headers["owner"]).status_code
        == 403
    )
    assert (
        api.post(
            roster,
            headers=headers["owner"],
            json={"user_id": str(users["new"]), "role": "owner"},
        ).status_code
        == 422
    )
    assert (
        api.post(
            roster,
            headers=headers["admin"],
            json={"user_id": str(uuid4()), "role": "viewer"},
        ).status_code
        == 404
    )

    assert (
        api.post(
            roster,
            headers=headers["admin"],
            json={"user_id": str(users["new"]), "role": "viewer"},
        ).status_code
        == 201
    )
    assert (
        api.post(
            roster,
            headers=headers["owner"],
            json={"user_id": str(users["new"]), "role": "viewer"},
        ).status_code
        == 409
    )
    assert (
        api.patch(
            f"{roster}/{users['new']}",
            headers=headers["admin"],
            json={"role": "editor"},
        ).status_code
        == 200
    )

    suspend(database.owner, users["new"])
    assert api.get(root, headers=headers["new"]).status_code == 401
    assert (
        api.patch(
            f"{roster}/{users['new']}",
            headers=headers["admin"],
            json={"role": "viewer"},
        ).status_code
        == 404
    )
    removed = api.delete(f"{roster}/{users['new']}", headers=headers["admin"])
    assert removed.status_code == 204 and not removed.content

    first = api.get(roster, headers=headers["viewer"], params={"limit": 2}).json()
    next_page = api.get(
        roster,
        headers=headers["viewer"],
        params={"limit": 2, "after": first["next_cursor"]},
    ).json()
    all_members = [entry["user_id"] for entry in first["items"] + next_page["items"]]
    assert all_members == sorted(
        str(users[role]) for role in ("owner", "admin", "editor", "viewer")
    )
    assert next_page["next_cursor"] is None

    personal = api.post(
        "/v1/workspaces",
        headers=headers["owner"],
        json={"name": "Private", "type": "personal"},
    ).json()
    personal_root = f"/v1/workspaces/{personal['id']}"
    assert (
        api.post(
            f"{personal_root}/members",
            headers=headers["owner"],
            json={"user_id": str(users["viewer"]), "role": "viewer"},
        ).status_code
        == 409
    )
    assert (
        api.post(
            f"{personal_root}/transfer-ownership",
            headers=headers["owner"],
            json={"user_id": str(users["viewer"])},
        ).status_code
        == 409
    )
    first_workspaces = api.get(
        "/v1/workspaces", headers=headers["owner"], params={"limit": 1}
    ).json()
    second_workspaces = api.get(
        "/v1/workspaces",
        headers=headers["owner"],
        params={"limit": 1, "after": first_workspaces["next_cursor"]},
    ).json()
    assert [
        row["id"] for row in first_workspaces["items"] + second_workspaces["items"]
    ] == sorted([personal["id"], workspace["id"]])
    assert second_workspaces["next_cursor"] is None

    transfer = f"{root}/transfer-ownership"
    assert (
        api.post(
            transfer, headers=headers["owner"], json={"user_id": str(users["outsider"])}
        ).status_code
        == 409
    )
    assert (
        api.post(
            transfer, headers=headers["admin"], json={"user_id": str(users["editor"])}
        ).status_code
        == 403
    )
    updated = api.post(
        transfer, headers=headers["owner"], json={"user_id": str(users["editor"])}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["owner_user_id"] == str(users["editor"])
    final_members = api.get(roster, headers=headers["viewer"]).json()["items"]
    roles = {entry["user_id"]: entry["role"] for entry in final_members}
    assert roles[str(users["editor"])] == "owner"
    assert roles[str(users["owner"])] == "admin"


def test_postgresql_permission_and_target_matrices_match_application(
    database: DisposableDatabase,
) -> None:
    roles = ["owner", "admin", "editor", "viewer", "unknown", "Owner", "", None]
    ids = [permission.value for permission in Permission] + [
        "workspace:delete",
        "",
        None,
    ]
    with database.runtime.connect() as conn:
        for role, permission_id in product(roles, ids):
            allowed = conn.scalar(
                text("SELECT knowledge_engine.workspace_permission_allows(:role, :id)"),
                {"role": role, "id": permission_id},
            )
            assert allowed is has_permission(role, cast(Permission, permission_id)), (
                role,
                permission_id,
            )
        for role, target in product(roles, repeat=2):
            allowed = conn.scalar(
                text(
                    "SELECT knowledge_engine.workspace_member_role_allows("
                    ":role, :target)"
                ),
                {"role": role, "target": target},
            )
            assert allowed is permits_membership_change(role, proposed_role=target), (
                role,
                target,
            )


def test_same_signed_token_resolves_live_permissions_per_workspace(
    api: TestClient, database: DisposableDatabase, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> None:
    users = {
        label: add_human(database.owner, f"live-{label}")
        for label in ("owner", "other", "member")
    }
    headers = {
        label: {
            "Authorization": "Bearer "
            + mint(key_pair[0], claims={"sub": f"live-{label}"})
        }
        for label in users
    }
    member = headers["member"]
    workspaces = Workspaces(database.runtime)
    first = workspaces.create(users["owner"], "First", "organization")
    second = workspaces.create(users["other"], "Second", "organization")
    first_path = f"/v1/workspaces/{first.id}"
    second_path = f"/v1/workspaces/{second.id}"
    workspaces.add_member(users["owner"], first.id, users["member"], "admin")
    workspaces.add_member(users["other"], second.id, users["member"], "viewer")
    assert (
        api.patch(first_path, headers=member, json={"name": "Allowed"}).status_code
        == 200
    )
    assert (
        api.patch(second_path, headers=member, json={"name": "Denied"}).status_code
        == 403
    )

    assert (
        api.patch(
            f"{first_path}/members/{users['member']}",
            headers=headers["owner"],
            json={"role": "editor"},
        ).status_code
        == 200
    )
    assert (
        api.patch(first_path, headers=member, json={"name": "Denied"}).status_code
        == 403
    )
    assert api.get(first_path, headers=member).status_code == 200

    assert (
        api.post(
            f"{first_path}/transfer-ownership",
            headers=headers["owner"],
            json={"user_id": str(users["member"])},
        ).status_code
        == 200
    )
    assert (
        api.patch(first_path, headers=member, json={"name": "Owner rename"}).status_code
        == 200
    )
    assert (
        api.post(
            f"{first_path}/transfer-ownership",
            headers=headers["owner"],
            json={"user_id": str(users["owner"])},
        ).status_code
        == 403
    )

    assert (
        api.delete(
            f"{second_path}/members/{users['member']}",
            headers=headers["other"],
        ).status_code
        == 204
    )
    assert api.get(second_path, headers=member).status_code == 404
    assert [
        item["id"] for item in api.get("/v1/workspaces", headers=member).json()["items"]
    ] == [str(first.id)]
    suspend(database.owner, users["member"])
    assert api.get(first_path, headers=member).status_code == 401
    assert api.get("/v1/workspaces", headers=member).status_code == 401


def test_rls_scope_role_and_connection_pool_reset(database: DisposableDatabase) -> None:
    repository = Workspaces(database.runtime)
    owner = add_human(database.owner, "scope-owner")
    second_owner = add_human(database.owner, "scope-other-owner")
    admin = add_human(database.owner, "scope-admin")
    viewer = add_human(database.owner, "scope-viewer")
    newcomer = add_human(database.owner, "scope-new")
    first = repository.create(owner, "One", "organization")
    second = repository.create(second_owner, "Two", "organization")
    repository.add_member(owner, first.id, admin, "admin")
    repository.add_member(owner, first.id, viewer, "viewer")
    repository.add_member(second_owner, second.id, admin, "viewer")

    workspace_ids = text("SELECT id FROM knowledge_engine.workspaces ORDER BY id")
    member_scopes = text(
        "SELECT DISTINCT workspace_id FROM knowledge_engine.workspace_memberships"
    )
    single_connection_pool = create_engine(
        database.settings.url(), pool_size=1, max_overflow=0, hide_parameters=True
    )
    try:
        with workspace_transaction(single_connection_pool, admin, first.id) as conn:
            backend_pid = conn.scalar(text("SELECT pg_backend_pid()"))
            assert conn.scalars(workspace_ids).all() == [first.id]
            assert conn.scalars(member_scopes).all() == [first.id]
        with single_connection_pool.connect() as conn:
            assert conn.scalar(text("SELECT pg_backend_pid()")) == backend_pid
            assert conn.scalars(workspace_ids).all() == []
            assert conn.scalars(member_scopes).all() == []

        with pytest.raises(RuntimeError, match="rollback"):
            with workspace_transaction(
                single_connection_pool, admin, second.id
            ) as conn:
                assert conn.scalars(workspace_ids).all() == [second.id]
                raise RuntimeError("rollback")
        with single_connection_pool.connect() as conn:
            assert conn.scalar(text("SELECT pg_backend_pid()")) == backend_pid
            assert conn.scalars(workspace_ids).all() == []
            assert conn.scalars(member_scopes).all() == []
            conn.execute(text("SELECT set_config('ke.actor_id', 'invalid', true)"))
            conn.execute(text("SELECT set_config('ke.workspace_id', 'invalid', true)"))
            assert conn.scalars(workspace_ids).all() == []

        with workspace_transaction(single_connection_pool, viewer, second.id) as conn:
            assert conn.scalars(workspace_ids).all() == []
            assert conn.scalars(member_scopes).all() == []
            assert (
                conn.execute(
                    text("UPDATE knowledge_engine.workspaces SET name = 'spoofed'")
                ).rowcount
                == 0
            )

        with workspace_transaction(single_connection_pool, admin, first.id) as conn:
            conn.execute(text("SELECT set_config('ke.role', 'owner', true)"))
            assert (
                conn.execute(
                    text(
                        "UPDATE knowledge_engine.workspace_memberships "
                        "SET role = 'viewer' WHERE user_id = :owner"
                    ),
                    {"owner": owner},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text(
                        "DELETE FROM knowledge_engine.workspace_memberships "
                        "WHERE user_id = :admin"
                    ),
                    {"admin": admin},
                ).rowcount
                == 0
            )

        denied_commands = (
            "SELECT id FROM knowledge_engine.users",
            "UPDATE knowledge_engine.workspaces SET owner_user_id = :newcomer",
            "UPDATE knowledge_engine.workspace_memberships SET user_id = :newcomer",
            "SELECT knowledge_engine.recover_workspace_owner(:first, :newcomer)",
            "SELECT knowledge_engine._workspace_context_uuid('ke.actor_id')",
            "INSERT INTO knowledge_engine.workspaces (name, type, owner_user_id) "
            "VALUES ('blocked', 'organization', :newcomer)",
            "UPDATE knowledge_engine.workspace_memberships SET role = 'admin' "
            "WHERE user_id = :viewer",
            "INSERT INTO knowledge_engine.workspace_memberships "
            "(workspace_id, workspace_type, user_id, role) "
            "VALUES (:second, 'organization', :newcomer, 'viewer')",
        )
        for sql in denied_commands:
            with pytest.raises(ProgrammingError) as denied:
                with workspace_transaction(
                    single_connection_pool, admin, first.id
                ) as conn:
                    conn.execute(
                        text(sql),
                        {
                            "first": first.id,
                            "second": second.id,
                            "newcomer": newcomer,
                            "viewer": viewer,
                        },
                    )
            assert isinstance(denied.value.orig, InsufficientPrivilege)
    finally:
        single_connection_pool.dispose()

    with database.owner.connect() as conn:
        policies = conn.execute(
            text(
                """
                SELECT relrowsecurity, relforcerowsecurity FROM pg_class
                WHERE oid IN ('knowledge_engine.workspaces'::regclass,
                              'knowledge_engine.workspace_memberships'::regclass)
                """
            )
        )
        assert [tuple(row) for row in policies] == [(True, True), (True, True)]
        assert (
            conn.scalar(
                text("SELECT rolbypassrls FROM pg_roles WHERE rolname = 'ke_runtime'")
            )
            is False
        )


def test_workspace_constraints_are_checked_on_commit(
    database: DisposableDatabase,
) -> None:
    repository = Workspaces(database.runtime)
    owner = add_human(database.owner, "constraint-owner")
    target = add_human(database.owner, "constraint-target")
    organization = repository.create(owner, "Organization", "organization")
    personal = repository.create(owner, "Personal", "personal")
    repository.add_member(owner, organization.id, target, "viewer")
    probes = (
        (
            "INSERT INTO knowledge_engine.workspaces (name, type, owner_user_id) "
            "VALUES ('No owner membership', 'organization', :owner)",
            ForeignKeyViolation,
        ),
        (
            "UPDATE knowledge_engine.workspace_memberships SET role = 'viewer' "
            "WHERE workspace_id = :organization AND user_id = :owner",
            ForeignKeyViolation,
        ),
        (
            "UPDATE knowledge_engine.workspaces SET owner_user_id = :target "
            "WHERE id = :organization",
            ForeignKeyViolation,
        ),
        (
            "UPDATE knowledge_engine.workspace_memberships SET role = 'owner' "
            "WHERE workspace_id = :organization AND user_id = :target",
            UniqueViolation,
        ),
        (
            "INSERT INTO knowledge_engine.workspace_memberships "
            "(workspace_id, workspace_type, user_id, role) "
            "VALUES (:personal, 'organization', :target, 'viewer')",
            ForeignKeyViolation,
        ),
        (
            "INSERT INTO knowledge_engine.workspace_memberships "
            "(workspace_id, workspace_type, user_id, role) "
            "VALUES (:personal, 'personal', :target, 'viewer')",
            CheckViolation,
        ),
        (
            "UPDATE knowledge_engine.workspaces SET type = 'organization' "
            "WHERE id = :personal",
            CheckViolation,
        ),
        (
            "UPDATE knowledge_engine.workspaces SET owner_user_id = :target "
            "WHERE id = :personal",
            CheckViolation,
        ),
    )
    for sql, expected in probes:
        with pytest.raises(IntegrityError) as invalid:
            with database.owner.begin() as conn:
                conn.execute(
                    text(sql),
                    {
                        "owner": owner,
                        "target": target,
                        "personal": personal.id,
                        "organization": organization.id,
                    },
                )
        assert isinstance(invalid.value.orig, expected)
    assert repository.get(owner, organization.id).owner_user_id == owner
    assert repository.get(owner, personal.id).owner_user_id == owner


def test_suspended_owner_recovery_keeps_identity_suspended(
    database: DisposableDatabase,
) -> None:
    repository = Workspaces(database.runtime)
    owner = add_human(database.owner, "recovery-owner")
    target = add_human(database.owner, "recovery-target")
    outsider = add_human(database.owner, "recovery-outsider")
    organization = repository.create(owner, "Organization", "organization")
    personal = repository.create(owner, "Personal", "personal")
    repository.add_member(owner, organization.id, target, "admin")
    suspend(database.owner, owner)
    assert repository.list_own(owner, None, 10) == []
    assert repository.get(target, organization.id).owner_user_id == owner
    with pytest.raises(WorkspaceForbidden):
        repository.transfer(target, organization.id, target)

    recover = text("SELECT knowledge_engine.recover_workspace_owner(:id, :target)")
    with database.owner.begin() as conn:
        assert conn.scalar(recover, {"id": personal.id, "target": target}) is False
        assert (
            conn.scalar(recover, {"id": organization.id, "target": outsider}) is False
        )
        assert conn.scalar(recover, {"id": organization.id, "target": target}) is True
        assert (
            conn.scalar(
                text("SELECT status FROM knowledge_engine.users WHERE id = :id"),
                {"id": owner},
            )
            == "suspended"
        )
    assert repository.get(target, organization.id).owner_user_id == target
    roles = {
        member.user_id: member.role
        for member in repository.list_members(target, organization.id, None, 10)
    }
    assert roles == {owner: "admin", target: "owner"}


@pytest.mark.parametrize(
    "competing_transfer", [False, True], ids=["revoke", "transfer"]
)
def test_concurrent_workspace_mutations_keep_one_owner(
    database: DisposableDatabase, competing_transfer: bool
) -> None:
    repository = Workspaces(database.runtime)
    owner = add_human(database.owner, f"race-owner-{competing_transfer}")
    target = add_human(database.owner, f"race-target-{competing_transfer}")
    alternate = add_human(database.owner, f"race-alternate-{competing_transfer}")
    workspace = repository.create(owner, "Race", "organization")
    repository.add_member(owner, workspace.id, target, "viewer")
    if competing_transfer:
        repository.add_member(owner, workspace.id, alternate, "viewer")
    concurrent_start = Barrier(2)

    def transfer() -> bool:
        concurrent_start.wait(timeout=5)
        try:
            repository.transfer(owner, workspace.id, target)
        except (WorkspaceConflict, WorkspaceForbidden):
            return False
        return True

    def challenge() -> bool:
        concurrent_start.wait(timeout=5)
        try:
            if competing_transfer:
                repository.transfer(owner, workspace.id, alternate)
            else:
                repository.remove_member(owner, workspace.id, target)
        except WorkspaceForbidden:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        transferred = pool.submit(transfer)
        challenger = pool.submit(challenge)
        transfer_succeeded = transferred.result(timeout=10)
        assert challenger.result(timeout=10) is not transfer_succeeded
    result = repository.get(owner, workspace.id)
    roles = {
        member.user_id: member.role
        for member in repository.list_members(owner, workspace.id, None, 10)
    }
    if competing_transfer:
        winner = target if transfer_succeeded else alternate
        loser = alternate if transfer_succeeded else target
        assert result.owner_user_id == winner
        assert roles == {owner: "admin", winner: "owner", loser: "viewer"}
    elif transfer_succeeded:
        assert result.owner_user_id == target
        assert roles == {owner: "admin", target: "owner"}
    else:
        assert result.owner_user_id == owner
        assert roles == {owner: "owner"}
