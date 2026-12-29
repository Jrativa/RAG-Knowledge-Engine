from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from conftest import DisposableDatabase
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi.testclient import TestClient
from jwt import PyJWK
from psycopg.errors import CheckViolation, ForeignKeyViolation
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import IntegrityError
from test_identity import AUDIENCE, ISSUER, JWKS_URL, mint
from test_identity import key_pair as key_pair
from test_workspaces_postgres import add_human

from knowledge_engine.identity.config import AuthSettings
from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.identity.tokens import JwksCache
from knowledge_engine.main import create_app
from knowledge_engine.provisioning.credentials import (
    ProvisioningCredential,
    verify_provisioning_credential,
)
from knowledge_engine.provisioning.operator import issue, register, suspend
from knowledge_engine.provisioning.repository import ProvisionedWorkspace, Provisioning
from knowledge_engine.service_accounts.credentials import resolve_service
from knowledge_engine.service_accounts.models import IssuedServiceKey, ServiceAccount
from knowledge_engine.service_accounts.repository import ServiceAccounts
from knowledge_engine.workspaces.models import Workspace
from knowledge_engine.workspaces.repository import Workspaces, workspace_transaction

pytestmark = [pytest.mark.integration, pytest.mark.isolation_integration]
_REFERENCE = "shared-external-id"
_PROVISION_URL = f"/v1/admin/provisioned-workspaces/{_REFERENCE}"
_ORGANIZATION_REQUEST = {
    "name": "Dedicated workspace",
    "service_account": {"name": "Connector", "allowed_scopes": ["workspace:read"]},
}


@dataclass(frozen=True, slots=True)
class Tenant:
    owner_id: UUID
    owner_subject: str
    workspace: Workspace
    account: ServiceAccount
    service: IssuedServiceKey
    integration_id: UUID
    provisioned: ProvisionedWorkspace
    operator_bearer: str = field(repr=False)
    proof: ProvisioningCredential = field(repr=False)
    bootstrap: IssuedServiceKey

    @property
    def workspace_url(self) -> str:
        return f"/v1/workspaces/{self.workspace.id}"

    @property
    def account_url(self) -> str:
        return f"{self.workspace_url}/service-accounts/{self.account.id}"


@dataclass(frozen=True, slots=True)
class Topology:
    first: Tenant
    second: Tenant
    member_id: UUID
    member_subject: str


@pytest.fixture(scope="module")
def database(disposable_database: DisposableDatabase) -> DisposableDatabase:
    disposable_database.upgrade("head")
    return disposable_database


@pytest.fixture
def topology(database: DisposableDatabase, tmp_path: Path) -> Topology:
    workspaces = Workspaces(database.runtime)
    accounts = ServiceAccounts(database.runtime)
    provisioner = Provisioning(database.runtime)
    suffix = uuid4().hex

    def tenant(label: str) -> Tenant:
        owner_subject = f"tenant-{label}-{suffix}"
        owner = add_human(database.owner, owner_subject)
        workspace = workspaces.create(owner, f"Workspace {label}", "organization")
        account = accounts.create(
            owner,
            workspace.id,
            "Existing service",
            None,
            ["workspace:read", "members:read"],
        )
        key = accounts.issue(owner, workspace.id, account.id, ["workspace:read"], 1)

        integration = register(database.owner, f"Integration {label} {suffix}")
        secret_file = tmp_path / f"{label}.key"
        issue(
            database.owner,
            integration,
            ["workspaces:provision", "bootstrap_keys:manage"],
            1,
            secret_file,
        )
        bearer = secret_file.read_text(encoding="ascii").strip()
        proof = verify_provisioning_credential(database.runtime, bearer)
        assert proof is not None
        provisioned, replayed = provisioner.put(
            proof,
            _REFERENCE,
            name="Dedicated workspace",
            initial_admin_user_id=owner,
            account_name="Connector",
            account_description=None,
            account_scopes=["workspace:read"],
        )
        assert not replayed
        bootstrap = provisioner.issue(proof, _REFERENCE, ["workspace:read"], 1)
        return Tenant(
            owner,
            owner_subject,
            workspace,
            account,
            key,
            integration,
            provisioned,
            bearer,
            proof,
            bootstrap,
        )

    first, second = tenant("a"), tenant("b")
    member_subject = f"shared-member-{suffix}"
    member_id = add_human(database.owner, member_subject)
    workspaces.add_member(first.owner_id, first.workspace.id, member_id, "admin")
    workspaces.add_member(second.owner_id, second.workspace.id, member_id, "viewer")
    return Topology(first, second, member_id, member_subject)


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


def _bearer(value: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {value}"}


def _human(key: RSAPrivateKey, subject: str) -> dict[str, str]:
    return _bearer(mint(key, claims={"sub": subject}))


def _listed_ids(api: TestClient, url: str, headers: dict[str, str]) -> set[str]:
    response = api.get(url, headers=headers)
    assert response.status_code == 200
    return {item["id"] for item in response.json()["items"]}


def test_human_workspace_roles_and_nested_objects_follow_the_selected_tenant(
    api: TestClient, topology: Topology, key_pair: tuple[RSAPrivateKey, PyJWK]
) -> None:
    first, second = topology.first, topology.second
    member = _human(key_pair[0], topology.member_subject)
    owner_a = _human(key_pair[0], first.owner_subject)
    owner_b = _human(key_pair[0], second.owner_subject)
    assert _listed_ids(api, "/v1/workspaces", member) == {
        str(first.workspace.id),
        str(second.workspace.id),
    }

    for tenant in (first, second):
        assert api.get(tenant.workspace_url, headers=member).status_code == 200
        roster = api.get(f"{tenant.workspace_url}/members", headers=member)
        assert roster.status_code == 200
        assert {row["user_id"] for row in roster.json()["items"]} == {
            str(tenant.owner_id),
            str(topology.member_id),
        }
    assert (
        api.patch(
            first.workspace_url, headers=member, json={"name": "Allowed"}
        ).status_code
        == 200
    )
    original = api.get(second.workspace_url, headers=owner_b).json()
    assert (
        api.patch(
            second.workspace_url, headers=member, json={"name": "Denied"}
        ).status_code
        == 403
    )
    assert api.get(second.workspace_url, headers=owner_b).json() == original
    assert api.get(second.workspace_url, headers=owner_a).status_code == 404

    assert _listed_ids(api, f"{first.workspace_url}/service-accounts", member) == {
        str(first.account.id),
    }
    assert api.get(second.account_url, headers=member).status_code == 403
    assert api.get(first.account_url, headers=member).status_code == 200
    assert api.get(second.account_url, headers=owner_b).status_code == 200
    wrong_account = f"{first.workspace_url}/service-accounts/{second.account.id}"
    assert api.get(wrong_account, headers=member).status_code == 404
    assert api.get(f"{wrong_account}/api-keys", headers=member).status_code == 404
    foreign_key = f"{first.account_url}/api-keys/{second.service.key.id}"
    assert api.delete(foreign_key, headers=member).status_code == 404
    assert _listed_ids(api, f"{second.account_url}/api-keys", owner_b) == {
        str(second.service.key.id),
    }
    assert api.get("/v1/me", headers=_bearer(second.service.api_key)).status_code == 200

    assert (
        api.delete(
            f"{first.workspace_url}/members/{topology.member_id}", headers=owner_a
        ).status_code
        == 204
    )
    for url in (
        first.workspace_url,
        f"{first.workspace_url}/members",
        first.account_url,
    ):
        assert api.get(url, headers=member).status_code == 404
    assert _listed_ids(api, "/v1/workspaces", member) == {str(second.workspace.id)}
    assert api.get(second.workspace_url, headers=member).status_code == 200


def test_service_scope_and_revocation_are_live_and_workspace_bound(
    api: TestClient,
    topology: Topology,
    key_pair: tuple[RSAPrivateKey, PyJWK],
    database: DisposableDatabase,
) -> None:
    first, second = topology.first, topology.second
    first_read = _bearer(first.service.api_key)
    second_read = _bearer(second.service.api_key)
    accounts = ServiceAccounts(database.runtime)
    roster_key = accounts.issue(
        first.owner_id, first.workspace.id, first.account.id, ["members:read"], 1
    )
    first_roster = _bearer(roster_key.api_key)

    prof = api.get("/v1/me", headers=first_read)
    assert prof.status_code == 200
    assert (prof.json()["workspace_id"], prof.json()["scopes"]) == (
        str(first.workspace.id),
        ["workspace:read"],
    )
    assert _listed_ids(api, "/v1/workspaces", first_read) == {str(first.workspace.id)}
    assert api.get(first.workspace_url, headers=first_read).status_code == 200
    assert (
        api.get(f"{first.workspace_url}/members", headers=first_read).status_code == 403
    )
    assert (
        api.get(f"{first.workspace_url}/members", headers=first_roster).status_code
        == 200
    )
    assert api.get(first.workspace_url, headers=first_roster).status_code == 403
    assert api.get("/v1/workspaces", headers=first_roster).status_code == 403
    for url in (
        second.workspace_url,
        f"{second.workspace_url}/members",
        second.account_url,
    ):
        assert api.get(url, headers=first_read).status_code == 404
    assert api.get(first.account_url, headers=first_read).status_code == 403
    assert (
        api.put(
            _PROVISION_URL, headers=first_read, json=_ORGANIZATION_REQUEST
        ).status_code
        == 401
    )
    assert (
        api.patch(
            first.workspace_url, headers=first_read, json={"name": "Denied"}
        ).status_code
        == 403
    )
    owner = _human(key_pair[0], first.owner_subject)
    assert (
        api.get(first.workspace_url, headers=owner).json()["name"]
        == first.workspace.name
    )

    assert (
        api.delete(
            f"{first.account_url}/api-keys/{first.service.key.id}", headers=owner
        ).status_code
        == 204
    )
    for target in ("/v1/me", first.workspace_url, "/v1/workspaces"):
        assert api.get(target, headers=first_read).status_code == 401
    assert (
        api.get(f"{first.workspace_url}/members", headers=first_roster).status_code
        == 200
    )
    assert api.get(second.workspace_url, headers=second_read).status_code == 200


def test_provisioning_namespaces_and_bootstrap_key_lifecycles_are_independent(
    api: TestClient,
    topology: Topology,
    database: DisposableDatabase,
    key_pair: tuple[RSAPrivateKey, PyJWK],
) -> None:
    first, second = topology.first, topology.second
    first_operator = _bearer(first.operator_bearer)
    second_operator = _bearer(second.operator_bearer)
    keys = f"{_PROVISION_URL}/bootstrap-keys"
    for tenant, headers in ((first, first_operator), (second, second_operator)):
        replay = api.put(
            _PROVISION_URL,
            headers=headers,
            json={
                **_ORGANIZATION_REQUEST,
                "initial_admin_user_id": str(tenant.owner_id),
            },
        )
        assert replay.status_code == 200
        assert replay.json()["workspace_id"] == str(tenant.provisioned.workspace_id)
        assert replay.json()["service_account_id"] == str(
            tenant.provisioned.service_account_id
        )
        assert _listed_ids(api, keys, headers) == {str(tenant.bootstrap.key.id)}
    assert first.provisioned.workspace_id != second.provisioned.workspace_id
    admin = _human(key_pair[0], first.owner_subject)
    bound_url = f"/v1/workspaces/{first.provisioned.workspace_id}"
    foreign_url = f"/v1/workspaces/{second.provisioned.workspace_id}"
    assert api.get(bound_url, headers=admin).status_code == 200
    roster = api.get(f"{bound_url}/members", headers=admin)
    assert roster.status_code == 200
    assert [
        (member["user_id"], member["role"]) for member in roster.json()["items"]
    ] == [
        (str(first.owner_id), "admin"),
    ]
    assert api.get(foreign_url, headers=admin).status_code == 404
    bootstrap = _bearer(first.bootstrap.api_key)
    assert api.get(bound_url, headers=bootstrap).status_code == 200
    assert api.get(foreign_url, headers=bootstrap).status_code == 404

    assert (
        api.delete(
            f"{keys}/{second.bootstrap.key.id}", headers=first_operator
        ).status_code
        == 404
    )
    assert _listed_ids(api, keys, second_operator) == {str(second.bootstrap.key.id)}
    assert api.get("/v1/me", headers=first_operator).status_code == 401
    assert api.get(first.workspace_url, headers=first_operator).status_code == 401

    suspend(database.owner, first.integration_id)
    assert api.get(keys, headers=first_operator).status_code == 401
    assert (
        api.put(
            _PROVISION_URL, headers=first_operator, json=_ORGANIZATION_REQUEST
        ).status_code
        == 401
    )
    assert _listed_ids(api, keys, second_operator) == {str(second.bootstrap.key.id)}
    for tenant in (first, second):
        bootstrap = _bearer(tenant.bootstrap.api_key)
        assert api.get("/v1/me", headers=bootstrap).status_code == 200
        assert (
            api.get(
                f"/v1/workspaces/{tenant.provisioned.workspace_id}", headers=bootstrap
            ).status_code
            == 200
        )

    assert (
        api.delete(
            f"{keys}/{second.bootstrap.key.id}", headers=second_operator
        ).status_code
        == 204
    )
    assert (
        api.get("/v1/me", headers=_bearer(second.bootstrap.api_key)).status_code == 401
    )
    assert (
        api.get("/v1/me", headers=_bearer(first.bootstrap.api_key)).status_code == 200
    )


_RLS_TABLES = {
    "documents",
    "ingestion_jobs",
    "document_chunks",
    "evaluation_datasets",
    "evaluation_dataset_versions",
    "evaluation_reports",
    "evaluation_runs",
    "ingestion_outbox",
    "knowledge_bases",
    "knowledge_base_indexing_profiles",
    "workspaces",
    "workspace_memberships",
    "service_accounts",
    "service_account_keys",
    "provisioning_integrations",
    "provisioning_credentials",
    "provisioned_workspaces",
}
_INGESTION_RUNTIME_FUNCTIONS = {
    "ingestion_upload_replay",
    "ingestion_reserve",
    "ingestion_reindex_replay",
    "ingestion_queue",
    "ingestion_delete",
}
_INGESTION_INTERNAL_FUNCTIONS = {
    "ingestion_require_write",
    "ingestion_tombstone",
    "ingestion_dispatch",
    "ingestion_dispatch_ack",
    "ingestion_claim",
    "ingestion_finish",
}
_SCOPE_FUNCTIONS = {
    "evaluation_corpus",
    "evaluation_context",
    # The evaluation worker uses the runtime role to act as the requester.
    "evaluation_run_dispatch",
    "evaluation_run_dispatch_ack",
    "evaluation_run_claim",
    "evaluation_run_finish",
    "dense_search",
    "lexical_search",
    *_INGESTION_RUNTIME_FUNCTIONS,
    "create_knowledge_base",
    "publish_indexing_profile",
    "knowledge_base_write_allows",
    "resolve_human_user",
    "workspace_role",
    "workspace_write_role",
    "list_own_workspaces",
    "create_owned_workspace",
    "transfer_workspace_owner",
    "service_key_write_allowed",
    "service_write_allows",
    "service_key_candidate",
    "service_context_scopes",
    "provisioning_candidate",
    "provision_workspace",
    "issue_bootstrap_key",
    "list_bootstrap_keys",
    "revoke_bootstrap_key",
}
_RUNTIME_FUNCTIONS = _SCOPE_FUNCTIONS | {
    "workspace_permission_allows",
    "workspace_member_role_allows",
    "service_scope_set_valid",
    "service_scopes_delegable",
    "service_scope_allows",
}


_EVALUATION_COLUMNS = {
    "evaluation_datasets": (
        "workspace_id",
        "knowledge_base_id",
        "id",
        "name",
        "created_at",
    ),
    "evaluation_dataset_versions": (
        "workspace_id",
        "knowledge_base_id",
        "dataset_id",
        "version",
        "digest",
        "corpus",
        "cases",
        "created_at",
    ),
    "evaluation_reports": (
        "workspace_id",
        "knowledge_base_id",
        "id",
        "dataset_id",
        "dataset_version",
        "report",
        "created_at",
    ),
    "evaluation_runs": (
        "workspace_id",
        "knowledge_base_id",
        "id",
        "dataset_id",
        "dataset_version",
        "configurations",
        "requested_by",
        "service_account_id",
        "service_key_id",
        "status",
        "attempts",
        "lease",
        "lease_until",
        "available_at",
        "retry_at",
        "claim",
        "claimed_until",
        "report_id",
        "error_code",
        "created_at",
        "started_at",
        "finished_at",
    ),
}


def test_effective_runtime_privileges_and_function_boundary(
    database: DisposableDatabase,
) -> None:
    with database.runtime.connect() as conn:
        role = conn.execute(
            text("""
            SELECT r.rolname, r.rolsuper, r.rolbypassrls, r.rolcreaterole,
                   pg_has_role(r.rolname, 'ke_migrate', 'MEMBER'),
                   pg_has_role(r.rolname, 'ke_bootstrap', 'MEMBER'),
                   has_schema_privilege(r.rolname, 'knowledge_engine', 'USAGE'),
                   has_schema_privilege(r.rolname, 'knowledge_engine', 'CREATE')
            FROM pg_roles AS r WHERE r.rolname = current_user
        """)
        ).one()
        assert tuple(role) == (
            "ke_runtime",
            False,
            False,
            False,
            False,
            False,
            True,
            False,
        )
        tables = {
            row.relname: (row.owner, row.relrowsecurity, row.relforcerowsecurity)
            for row in conn.execute(
                text("""
                SELECT c.relname, pg_get_userbyid(c.relowner) AS owner,
                       c.relrowsecurity, c.relforcerowsecurity
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'knowledge_engine' AND c.relkind = 'r'
            """)
            )
        }
        assert tables == {
            **dict.fromkeys(_RLS_TABLES, ("ke_migrate", True, True)),
            "users": ("ke_migrate", False, False),
        }
        table_grants = {
            (row.relname, row.privilege)
            for row in conn.execute(
                text("""
                SELECT c.relname, privilege
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                CROSS JOIN unnest(ARRAY[
                    'SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE',
                    'REFERENCES', 'TRIGGER', 'MAINTAIN'
                ]) AS p(privilege)
                WHERE n.nspname = 'knowledge_engine' AND c.relkind = 'r'
                    AND has_table_privilege(current_user, c.oid, privilege)
            """)
            )
        }
        assert table_grants == {
            *(
                (table, permission)
                for table in _EVALUATION_COLUMNS
                for permission in ("SELECT", "INSERT")
            ),
            ("workspaces", "SELECT"),
            ("workspace_memberships", "SELECT"),
            ("workspace_memberships", "DELETE"),
            ("service_accounts", "SELECT"),
            ("knowledge_bases", "SELECT"),
            ("knowledge_bases", "DELETE"),
            ("knowledge_base_indexing_profiles", "SELECT"),
        }
        columns = {
            (row.relname, row.attname, row.privilege)
            for row in conn.execute(
                text("""
                SELECT c.relname, a.attname, privilege
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                JOIN pg_attribute AS a ON a.attrelid = c.oid
                CROSS JOIN unnest(ARRAY[
                    'SELECT', 'INSERT', 'UPDATE', 'REFERENCES'
                ]) AS p(privilege)
                WHERE n.nspname = 'knowledge_engine' AND c.relkind = 'r'
                    AND a.attnum > 0 AND NOT a.attisdropped
                    AND has_column_privilege(current_user, c.oid, a.attnum, privilege)
            """)
            )
        }
        protected = _RLS_TABLES - {
            "workspaces",
            "workspace_memberships",
            "service_accounts",
            "service_account_keys",
            "knowledge_bases",
            "knowledge_base_indexing_profiles",
            "documents",
            "ingestion_jobs",
        }
        assert not {table for table, _, _ in columns} & (
            (protected - _EVALUATION_COLUMNS.keys()) | {"users"}
        )
        assert {row for row in columns if row[0] in _EVALUATION_COLUMNS} == {
            (table, column, permission)
            for table, fields in _EVALUATION_COLUMNS.items()
            for column in fields
            for permission in ("SELECT", "INSERT")
        }
        assert {
            (table, col)
            for table, col, privilege in columns
            if table in {"documents", "ingestion_jobs"} and privilege == "SELECT"
        } == {
            *(
                ("documents", col)
                for col in (
                    "id",
                    "workspace_id",
                    "knowledge_base_id",
                    "filename",
                    "content_type",
                    "byte_size",
                    "state",
                    "current_generation",
                    "created_at",
                    "updated_at",
                )
            ),
            *(
                ("ingestion_jobs", col)
                for col in (
                    "id",
                    "workspace_id",
                    "knowledge_base_id",
                    "document_id",
                    "indexing_version",
                    "kind",
                    "status",
                    "attempts",
                    "error_code",
                    "created_at",
                    "updated_at",
                )
            ),
        }
        key_metadata = {
            "id",
            "workspace_id",
            "service_account_id",
            "created_by",
            "scopes",
            "created_at",
            "expires_at",
            "revoked_at",
            "created_by_integration_id",
        }
        assert {
            col
            for table, col, permission in columns
            if table == "service_account_keys" and permission == "SELECT"
        } == key_metadata
        assert {
            (table, col, permission)
            for table, col, permission in columns
            if permission != "SELECT"
        } == {
            *(
                (table, column, "INSERT")
                for table, fields in _EVALUATION_COLUMNS.items()
                for column in fields
            ),
            ("workspaces", "name", "UPDATE"),
            ("workspace_memberships", "role", "UPDATE"),
            *{
                ("workspace_memberships", col, "INSERT")
                for col in ("workspace_id", "workspace_type", "user_id", "role")
            },
            *{
                ("service_accounts", col, "UPDATE")
                for col in ("name", "description", "status", "allowed_scopes")
            },
            *{
                ("service_accounts", col, "INSERT")
                for col in ("workspace_id", "name", "description", "allowed_scopes")
            },
            *{
                ("service_account_keys", col, "INSERT")
                for col in (
                    "id",
                    "workspace_id",
                    "service_account_id",
                    "scopes",
                    "digest",
                    "expires_at",
                )
            },
            ("service_account_keys", "revoked_at", "UPDATE"),
            *{
                ("knowledge_bases", col, "UPDATE")
                for col in (
                    "name",
                    "description",
                    "retrieval_top_k",
                    "ranking_mode",
                    "retrieval_strategy",
                    "query_rewrite",
                )
            },
        }

        functions = conn.execute(
            text("""
            SELECT p.proname, pg_get_userbyid(p.proowner) AS owner, p.prosecdef,
                   p.proconfig,
                   has_function_privilege(current_user, p.oid, 'EXECUTE') AS runtime,
                   EXISTS (
                       SELECT FROM aclexplode(
                           coalesce(p.proacl, acldefault('f', p.proowner))
                       )
                       WHERE grantee = 0 AND privilege_type = 'EXECUTE'
                   ) AS public
            FROM pg_proc AS p
            JOIN pg_namespace AS n ON n.oid = p.pronamespace
            WHERE n.nspname = 'knowledge_engine'
        """)
        ).all()
        assert sorted(row.proname for row in functions if row.runtime) == sorted(
            _RUNTIME_FUNCTIONS
        )
        assert sorted(row.proname for row in functions if row.prosecdef) == sorted(
            _SCOPE_FUNCTIONS | _INGESTION_INTERNAL_FUNCTIONS
        )
        pinned = ["search_path=pg_catalog, pg_temp"]
        # Approximate search also scopes its HNSW settings to the call.
        hnsw = ["hnsw.ef_search=200", "hnsw.iterative_scan=relaxed_order"]
        for row in functions:
            expected = pinned + hnsw if row.proname == "dense_search" else pinned
            assert (row.owner, row.proconfig, row.public) == (
                "ke_migrate",
                expected,
                False,
            ), row.proname


def test_bound_database_constraints_reject_cross_tenant_creators_and_bindings(
    database: DisposableDatabase, topology: Topology
) -> None:
    first, second = topology.first, topology.second
    key_insert = """
        INSERT INTO knowledge_engine.service_account_keys
            (id, workspace_id, service_account_id, created_by,
             created_by_integration_id, scopes, digest, expires_at)
        VALUES (:id, :workspace, :account, :human, :integration,
            ARRAY['workspace:read'], :digest,
            statement_timestamp() + interval '24 hours'
        )
    """
    account_insert = """
        INSERT INTO knowledge_engine.service_accounts
            (workspace_id, name, created_by, created_by_integration_id, allowed_scopes)
        VALUES (:workspace, 'Invalid fixture', :human, :integration,
            ARRAY['workspace:read'])
    """
    attempts = (
        (
            key_insert,
            first.workspace.id,
            second.account.id,
            first.owner_id,
            None,
            ForeignKeyViolation,
        ),
        (
            key_insert,
            first.provisioned.workspace_id,
            first.provisioned.service_account_id,
            None,
            second.integration_id,
            ForeignKeyViolation,
        ),
        (
            key_insert,
            first.provisioned.workspace_id,
            first.provisioned.service_account_id,
            first.owner_id,
            first.integration_id,
            CheckViolation,
        ),
        (
            account_insert,
            first.provisioned.workspace_id,
            None,
            None,
            second.integration_id,
            ForeignKeyViolation,
        ),
        (
            account_insert,
            first.provisioned.workspace_id,
            None,
            first.owner_id,
            first.integration_id,
            CheckViolation,
        ),
        (account_insert, first.workspace.id, None, None, None, CheckViolation),
    )
    for statement, workspace, account, human, integration, expected in attempts:
        with pytest.raises(IntegrityError) as caught:
            with database.owner.connect() as conn:
                conn.execute(
                    text(statement),
                    {
                        "id": uuid4(),
                        "workspace": workspace,
                        "account": account,
                        "human": human,
                        "integration": integration,
                        "digest": bytes(32),
                    },
                )
        assert isinstance(caught.value.orig, expected)
    with pytest.raises(IntegrityError) as nonmember_owner:
        with database.owner.connect() as conn:
            conn.execute(
                text("""
                    INSERT INTO knowledge_engine.workspace_memberships
                        (workspace_id, workspace_type, user_id, role)
                    VALUES (:workspace, 'organization', :user_id, 'owner')
                """),
                {
                    "workspace": first.provisioned.workspace_id,
                    "user_id": topology.member_id,
                },
            )
            conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert isinstance(nonmember_owner.value.orig, ForeignKeyViolation)

    # Positive controls confirm both originally valid bindings remain accessible.
    assert (
        ServiceAccounts(database.runtime).get(
            first.owner_id, first.workspace.id, first.account.id
        )
        == first.account
    )
    assert Provisioning(database.runtime).keys(first.proof, _REFERENCE, None, 10) == [
        first.bootstrap.key,
    ]


_CONTEXT = text("""
    SELECT nullif(current_setting('ke.actor_id', true), ''),
           nullif(current_setting('ke.workspace_id', true), ''),
           nullif(current_setting('ke.service_account_id', true), ''),
           nullif(current_setting('ke.service_key_id', true), '')
""")
_VISIBLE_WORKSPACES = text("SELECT id FROM knowledge_engine.workspaces")
_VISIBLE_MEMBERS = text("SELECT user_id FROM knowledge_engine.workspace_memberships")
_VISIBLE_ACCOUNTS = text("SELECT id FROM knowledge_engine.service_accounts")
_VISIBLE_KEY_METADATA = text("SELECT id FROM knowledge_engine.service_account_keys")
_BACKEND_PID = text("SELECT pg_backend_pid()")


class _RollbackProbe(Exception):
    """End a synthetic test transaction with a rollback."""


@contextmanager
def _end_with(
    operation: AbstractContextManager[Connection], rollback: bool
) -> Iterator[Connection]:
    expected = pytest.raises(_RollbackProbe) if rollback else nullcontext()
    with expected, operation as conn:
        yield conn
        if rollback:
            raise _RollbackProbe


def _assert_clean_checkout(engine: Engine, pid: int) -> None:
    with engine.connect() as conn:
        assert conn.scalar(_BACKEND_PID) == pid
        assert tuple(conn.execute(_CONTEXT).one()) == (None, None, None, None)
        assert conn.scalars(_VISIBLE_WORKSPACES).all() == []
        assert conn.scalars(_VISIBLE_MEMBERS).all() == []
        assert conn.scalars(_VISIBLE_ACCOUNTS).all() == []
        assert conn.scalars(_VISIBLE_KEY_METADATA).all() == []


@pytest.mark.parametrize("rollback", [False, True], ids=["commit", "rollback"])
def test_runtime_pool_reuses_one_backend_without_leaking_principal_context(
    database: DisposableDatabase, topology: Topology, rollback: bool
) -> None:
    first, second = topology.first, topology.second
    pool = create_engine(
        database.settings.url(), pool_size=1, max_overflow=0, hide_parameters=True
    )
    try:
        with pool.connect() as conn:
            pid = conn.scalar(_BACKEND_PID)
        assert isinstance(pid, int)
        _assert_clean_checkout(pool, pid)
        verified = resolve_service(pool, second.service.api_key)
        assert isinstance(verified, ServicePrincipal)

        with _end_with(
            workspace_transaction(pool, topology.member_id, first.workspace.id),
            rollback,
        ) as conn:
            assert conn.scalar(_BACKEND_PID) == pid
            assert tuple(conn.execute(_CONTEXT).one()) == (
                str(topology.member_id),
                str(first.workspace.id),
                None,
                None,
            )
            assert conn.scalars(_VISIBLE_WORKSPACES).all() == [first.workspace.id]
            assert set(conn.scalars(_VISIBLE_MEMBERS)) == {
                first.owner_id,
                topology.member_id,
            }
            assert conn.scalars(_VISIBLE_ACCOUNTS).all() == [first.account.id]
            assert conn.scalars(_VISIBLE_KEY_METADATA).all() == [first.service.key.id]
        _assert_clean_checkout(pool, pid)

        with _end_with(
            workspace_transaction(pool, verified, second.workspace.id), rollback
        ) as conn:
            assert conn.scalar(_BACKEND_PID) == pid
            assert tuple(conn.execute(_CONTEXT).one()) == (
                None,
                str(second.workspace.id),
                str(second.account.id),
                str(second.service.key.id),
            )
            assert conn.scalars(_VISIBLE_WORKSPACES).all() == [second.workspace.id]
            assert conn.scalars(_VISIBLE_MEMBERS).all() == []
            assert conn.scalars(_VISIBLE_ACCOUNTS).all() == []
            assert conn.scalars(_VISIBLE_KEY_METADATA).all() == []
        _assert_clean_checkout(pool, pid)

        with _end_with(pool.begin(), rollback) as conn:
            assert conn.scalar(_BACKEND_PID) == pid
            assert tuple(conn.execute(_CONTEXT).one()) == (None, None, None, None)
            bootstrap = conn.scalars(
                text("""
                    SELECT knowledge_engine.list_bootstrap_keys(
                        :credential_id, :proof, :ref, NULL, 10
                    )
                """),
                {
                    "credential_id": first.proof.id,
                    "proof": first.proof.secret,
                    "ref": _REFERENCE,
                },
            ).all()
            assert [row["id"] for row in bootstrap] == [str(first.bootstrap.key.id)]
            assert conn.scalars(_VISIBLE_WORKSPACES).all() == []
            assert conn.scalars(_VISIBLE_MEMBERS).all() == []
            assert conn.scalars(_VISIBLE_ACCOUNTS).all() == []
            assert conn.scalars(_VISIBLE_KEY_METADATA).all() == []
        _assert_clean_checkout(pool, pid)

        with workspace_transaction(
            pool, topology.member_id, second.workspace.id
        ) as conn:
            assert conn.scalar(_BACKEND_PID) == pid
            assert conn.scalars(_VISIBLE_WORKSPACES).all() == [second.workspace.id]
            assert set(conn.scalars(_VISIBLE_MEMBERS)) == {
                second.owner_id,
                topology.member_id,
            }
        _assert_clean_checkout(pool, pid)
    finally:
        pool.dispose()
