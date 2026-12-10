"""Offline operator commands for Phase 1.5 integration credentials."""

import argparse
import os
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from knowledge_engine.core.config import DatabaseSettings
from knowledge_engine.core.database import create_database_engine
from knowledge_engine.provisioning.credentials import (
    SCOPES,
    generate_provisioning_credential,
)


class OperatorError(Exception):
    """An operator command could not be completed."""


def register(engine: Engine, name: str) -> UUID:
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 120 or "\0" in clean_name:
        raise OperatorError(
            "Supply a nonblank integration name of up to 120 characters"
        )
    with engine.begin() as conn:
        value = conn.scalar(
            text("""
                INSERT INTO knowledge_engine.provisioning_integrations (name)
                VALUES (:name) RETURNING id
            """),
            {"name": clean_name},
        )
    if not isinstance(value, UUID):
        raise OperatorError("Integration registration failed")
    return value


def suspend(engine: Engine, integration_id: UUID) -> None:
    with engine.begin() as conn:
        result = conn.scalar(
            text("""
                UPDATE knowledge_engine.provisioning_integrations
                SET status = 'suspended'
                WHERE id = :integration RETURNING id
            """),
            {"integration": integration_id},
        )
        if result is None:
            raise OperatorError("Integration not found")


def issue(
    engine: Engine, integration_id: UUID, scopes: list[str], days: int, output: Path
) -> UUID:
    if (
        not scopes
        or len(set(scopes)) != len(scopes)
        or not set(scopes) <= set(SCOPES)
        or not 1 <= days <= 90
    ):
        raise OperatorError(
            "Supply distinct supported scopes and a lifetime of 1–90 days"
        )
    credential = generate_provisioning_credential()
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    complete = False
    try:
        with (
            os.fdopen(descriptor, "w", encoding="ascii") as file,
            engine.begin() as conn,
        ):
            if (
                conn.scalar(
                    text("""
                    SELECT id FROM knowledge_engine.provisioning_integrations
                    WHERE id = :integration AND status = 'active' FOR SHARE
                """),
                    {"integration": integration_id},
                )
                is None
            ):
                raise OperatorError("Active integration not found")
            conn.execute(
                text("""
                    INSERT INTO knowledge_engine.provisioning_credentials
                        (id, integration_id, digest, scopes, expires_at)
                    VALUES (:id, :integration, :digest, :scopes,
                        pg_catalog.statement_timestamp()
                            + pg_catalog.make_interval(hours => :hours))
                """),
                {
                    "id": credential.id,
                    "integration": integration_id,
                    "digest": credential.digest,
                    "scopes": sorted(scopes),
                    "hours": days * 24,
                },
            )
            file.write(credential.raw + "\n")
            file.flush()
            os.fsync(file.fileno())
        complete = True
        return credential.id
    finally:
        if not complete:
            output.unlink(missing_ok=True)


def revoke(engine: Engine, integration_id: UUID, credential_id: UUID) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("""
                SELECT id FROM knowledge_engine.provisioning_integrations
                WHERE id = :integration FOR SHARE
            """),
            {"integration": integration_id},
        )
        if (
            conn.scalar(
                text("""
                UPDATE knowledge_engine.provisioning_credentials
                SET revoked_at = coalesce(revoked_at, pg_catalog.statement_timestamp())
                WHERE integration_id = :integration AND id = :credential RETURNING id
            """),
                {"integration": integration_id, "credential": credential_id},
            )
            is None
        ):
            raise OperatorError("Provisioning credential not found")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("register")
    add.add_argument("name")
    pause = commands.add_parser("suspend")
    pause.add_argument("integration_id", type=UUID)
    mint = commands.add_parser("issue")
    mint.add_argument("integration_id", type=UUID)
    mint.add_argument("--scope", choices=SCOPES, action="append", required=True)
    mint.add_argument("--expires-in-days", type=int, default=30)
    mint.add_argument("--output", type=Path, required=True)
    remove = commands.add_parser("revoke")
    remove.add_argument("integration_id", type=UUID)
    remove.add_argument("credential_id", type=UUID)
    arguments = parser.parse_args()
    engine = None
    try:
        settings = DatabaseSettings()
        if settings.user != "ke_migrate":
            raise OperatorError("Use the ke_migrate database account")
        engine = create_database_engine(settings)
        if arguments.command == "register":
            print(register(engine, arguments.name))
        elif arguments.command == "suspend":
            suspend(engine, arguments.integration_id)
        elif arguments.command == "issue":
            print(
                issue(
                    engine,
                    arguments.integration_id,
                    arguments.scope,
                    arguments.expires_in_days,
                    arguments.output,
                )
            )
        else:
            revoke(engine, arguments.integration_id, arguments.credential_id)
    except OperatorError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, SQLAlchemyError, ValueError):
        print("Operator command failed", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
