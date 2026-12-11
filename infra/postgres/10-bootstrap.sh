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

if [[ -n "${KE_INGESTION_WORKER_PASSWORD:-}" ]] &&
   [[ "$KE_INGESTION_WORKER_PASSWORD" == "$POSTGRES_PASSWORD" ||
      "$KE_INGESTION_WORKER_PASSWORD" == "$KE_MIGRATION_PASSWORD" ||
      "$KE_INGESTION_WORKER_PASSWORD" == "$KE_RUNTIME_PASSWORD" ]]; then
    echo 'Ingestion requires a distinct database password.' >&2
    exit 1
fi
export KE_INGESTION_WORKER_PASSWORD="${KE_INGESTION_WORKER_PASSWORD:-}"

psql --no-psqlrc --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 <<'SQL'
\getenv migration_password KE_MIGRATION_PASSWORD
\getenv runtime_password KE_RUNTIME_PASSWORD
\getenv worker_password KE_INGESTION_WORKER_PASSWORD

BEGIN;
CREATE EXTENSION vector WITH SCHEMA public;

CREATE ROLE ke_migrate LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS PASSWORD :'migration_password';
CREATE ROLE ke_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
    NOBYPASSRLS PASSWORD :'runtime_password';

CREATE ROLE ke_ingestion_worker NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOREPLICATION NOBYPASSRLS;
SELECT length(:'worker_password') > 0 AS enable_worker \gset
\if :enable_worker
ALTER ROLE ke_ingestion_worker LOGIN PASSWORD :'worker_password';
\endif

REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"DBNAME" TO ke_migrate, ke_runtime, ke_ingestion_worker;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO ke_migrate, ke_runtime;

CREATE SCHEMA knowledge_engine AUTHORIZATION ke_migrate;
CREATE SCHEMA ke_migrations AUTHORIZATION ke_migrate;
GRANT USAGE ON SCHEMA knowledge_engine TO ke_ingestion_worker;
COMMIT;
SQL
