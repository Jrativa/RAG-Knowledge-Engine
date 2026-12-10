from dataclasses import dataclass
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import Engine, text

from knowledge_engine.provisioning.credentials import ProvisioningCredential
from knowledge_engine.service_accounts.credentials import generate_credential
from knowledge_engine.service_accounts.models import (
    IssuedServiceKey,
    ServiceKey,
    ServiceScope,
)

_KEY = TypeAdapter(ServiceKey)


@dataclass(frozen=True, slots=True)
class ProvisionedWorkspace:
    external_ref: str
    workspace_id: UUID
    service_account_id: UUID


def _bound(credential: ProvisioningCredential, external_ref: str) -> dict[str, object]:
    return {"id": credential.id, "secret": credential.secret, "ref": external_ref}


class Provisioning:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def put(
        self,
        credential: ProvisioningCredential,
        external_ref: str,
        *,
        name: str,
        initial_admin_user_id: UUID | None,
        account_name: str,
        account_description: str | None,
        account_scopes: list[ServiceScope],
    ) -> tuple[ProvisionedWorkspace, bool]:
        with self.engine.begin() as conn:
            row = conn.execute(
                text(
                    "SELECT workspace_id, service_account_id, replayed "
                    "FROM knowledge_engine.provision_workspace("
                    ":id, :secret, :ref, :name, :admin, :account, "
                    ":description, :scopes)"
                ),
                {
                    **_bound(credential, external_ref),
                    "name": name,
                    "admin": initial_admin_user_id,
                    "account": account_name,
                    "description": account_description,
                    "scopes": account_scopes,
                },
            ).one()
            return ProvisionedWorkspace(
                external_ref, row.workspace_id, row.service_account_id
            ), bool(row.replayed)

    def issue(
        self,
        credential: ProvisioningCredential,
        external_ref: str,
        scopes: list[ServiceScope],
        days: int,
    ) -> IssuedServiceKey:
        key = generate_credential()
        with self.engine.begin() as conn:
            metadata = conn.scalar(
                text(
                    "SELECT knowledge_engine.issue_bootstrap_key("
                    ":id, :secret, :ref, :new_id, :digest, :scopes, :days)"
                ),
                {
                    **_bound(credential, external_ref),
                    "new_id": key.id,
                    "digest": key.digest,
                    "scopes": scopes,
                    "days": days,
                },
            )
            public_metadata = _KEY.validate_python(metadata)
        return IssuedServiceKey(public_metadata, key.raw)

    def keys(
        self,
        credential: ProvisioningCredential,
        external_ref: str,
        after: UUID | None,
        size: int,
    ) -> list[ServiceKey]:
        with self.engine.begin() as conn:
            rows = conn.scalars(
                text(
                    "SELECT knowledge_engine.list_bootstrap_keys("
                    ":id, :secret, :ref, :after, :size)"
                ),
                {**_bound(credential, external_ref), "after": after, "size": size},
            )
            return [_KEY.validate_python(row) for row in rows]

    def revoke(
        self, credential: ProvisioningCredential, external_ref: str, key_id: UUID
    ) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    "SELECT knowledge_engine.revoke_bootstrap_key("
                    ":id, :secret, :ref, :key_id)"
                ),
                {**_bound(credential, external_ref), "key_id": key_id},
            )
