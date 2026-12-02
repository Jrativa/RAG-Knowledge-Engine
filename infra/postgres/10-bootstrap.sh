#!/usr/bin/env bash
set -euo pipefail

: "${KE_MIGRATION_PASSWORD:?Set KE_MIGRATION_PASSWORD}"
: "${KE_RUNTIME_PASSWORD:?Set KE_RUNTIME_PASSWORD}"

if [[ "$POSTGRES_PASSWORD" == "$KE_MIGRATION_PASSWORD" ||
      "$POSTGRES_PASSWORD" == "$KE_RUNTIME_PASSWORD" ||
      "$KE_MIGRATION_PASSWORD" == "$KE_RUNTIME_PASSWORD" ]]; then
    echo 'Database bootstrap requires three distinct passwords.' >&2
    exit 1
fi

psql --no-psqlrc --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 <<'SQL'
\getenv migration_password KE_MIGRATION_PASSWORD
\getenv runtime_password KE_RUNTIME_PASSWORD

BEGIN;
CREATE EXTENSION vector WITH SCHEMA public;

CREATE ROLE ke_migrate LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS PASSWORD :'migration_password';
CREATE ROLE ke_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS PASSWORD :'runtime_password';

REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"DBNAME" TO ke_migrate, ke_runtime;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO ke_migrate, ke_runtime;

CREATE SCHEMA knowledge_engine AUTHORIZATION ke_migrate;
CREATE SCHEMA ke_migrations AUTHORIZATION ke_migrate;
COMMIT;
SQL
