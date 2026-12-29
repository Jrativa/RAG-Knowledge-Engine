"""Queue evaluation runs for a worker that executes them as the requester.

See ADR 0021. The runtime role inserts runs through RLS and reads them like
reports. It never updates them directly: claiming, lease fencing, retries,
and completion go through SECURITY DEFINER functions.
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

MAX_ATTEMPTS = 3
LEASE = "15 minutes"

_SERVICE_READ = (
    "(knowledge_engine.service_scope_allows(workspace_id, 'evaluations:read') "
    "AND knowledge_engine.service_scope_allows(workspace_id, 'knowledge_bases:read'))"
)
_WRITE_SCOPES = (
    "ARRAY['knowledge_bases:read', 'retrieval:query', "
    "'evaluations:read', 'evaluations:write']"
)
# The requester columns must name the credential that set the transaction
# context, so a run cannot be queued on behalf of someone else.
_CONTEXT = "nullif(pg_catalog.current_setting('{}', true), '')::uuid"
_REQUESTER = f"""
    requested_by IS NOT DISTINCT FROM {_CONTEXT.format("ke.actor_id")}
    AND service_account_id IS NOT DISTINCT FROM
        {_CONTEXT.format("ke.service_account_id")}
    AND service_key_id IS NOT DISTINCT FROM {_CONTEXT.format("ke.service_key_id")}
"""

_FUNCTIONS = (
    "evaluation_run_dispatch(uuid)",
    "evaluation_run_dispatch_ack(uuid, uuid)",
    "evaluation_run_claim(uuid, uuid)",
    "evaluation_run_finish(uuid, uuid, uuid, text, boolean)",
)


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE knowledge_engine.evaluation_runs (
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            dataset_id uuid NOT NULL,
            dataset_version integer NOT NULL,
            configurations jsonb NOT NULL
                CHECK (jsonb_typeof(configurations) = 'array'),
            requested_by uuid REFERENCES knowledge_engine.users(id)
                ON DELETE CASCADE,
            service_account_id uuid,
            service_key_id uuid,
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
            attempts integer NOT NULL DEFAULT 0
                CHECK (attempts BETWEEN 0 AND {MAX_ATTEMPTS}),
            lease uuid,
            lease_until timestamptz,
            -- When the dispatcher may publish the run again.
            available_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            -- When a failed attempt may be retried.
            retry_at timestamptz,
            claim uuid,
            claimed_until timestamptz,
            report_id uuid,
            error_code text CHECK (error_code ~ '^[a-z_]{{1,40}}$'),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            started_at timestamptz,
            finished_at timestamptz,
            PRIMARY KEY (workspace_id, knowledge_base_id, id),
            FOREIGN KEY (workspace_id, knowledge_base_id, dataset_id, dataset_version)
                REFERENCES knowledge_engine.evaluation_dataset_versions
                ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, knowledge_base_id, report_id)
                REFERENCES knowledge_engine.evaluation_reports
                ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, service_account_id)
                REFERENCES knowledge_engine.service_accounts(workspace_id, id)
                ON DELETE CASCADE,
            CHECK ((requested_by IS NULL) <> (service_key_id IS NULL)),
            CHECK ((service_account_id IS NULL) = (service_key_id IS NULL)),
            CHECK ((status = 'running') = (lease IS NOT NULL)),
            CHECK ((lease IS NULL) = (lease_until IS NULL)),
            CHECK ((status = 'succeeded') = (report_id IS NOT NULL)),
            CHECK ((status = 'failed') = (error_code IS NOT NULL)),
            CHECK ((status IN ('succeeded', 'failed')) = (finished_at IS NOT NULL))
        );
        CREATE INDEX evaluation_runs_due_idx ON knowledge_engine.evaluation_runs
            (available_at) WHERE status IN ('queued', 'running');
        CREATE INDEX evaluation_runs_active_idx ON knowledge_engine.evaluation_runs
            (workspace_id) WHERE status IN ('queued', 'running');

        REVOKE ALL ON knowledge_engine.evaluation_runs FROM PUBLIC, ke_runtime;
        ALTER TABLE knowledge_engine.evaluation_runs ENABLE ROW LEVEL SECURITY;
        ALTER TABLE knowledge_engine.evaluation_runs FORCE ROW LEVEL SECURITY;
        GRANT SELECT, INSERT ON knowledge_engine.evaluation_runs TO ke_runtime;
        CREATE POLICY evaluation_runs_owner_all ON knowledge_engine.evaluation_runs
            FOR ALL TO ke_migrate USING (true) WITH CHECK (true);
        CREATE POLICY evaluation_runs_read ON knowledge_engine.evaluation_runs
            FOR SELECT TO ke_runtime USING (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id),
                    'knowledge_bases:read'
                ) OR {_SERVICE_READ}
            );
        CREATE POLICY evaluation_runs_insert ON knowledge_engine.evaluation_runs
            FOR INSERT TO ke_runtime WITH CHECK (
                status = 'queued' AND attempts = 0 AND lease IS NULL
                AND claim IS NULL AND report_id IS NULL AND {_REQUESTER}
                AND (
                    knowledge_engine.workspace_write_role(
                        workspace_id, NULL, 'knowledge_bases:update'
                    ) IS NOT NULL
                    OR knowledge_engine.service_write_allows(
                        workspace_id, {_WRITE_SCOPES}
                    )
                )
            );
    """)
    _queue_functions()
    for signature in _FUNCTIONS:
        op.execute(f"""
            REVOKE ALL ON FUNCTION knowledge_engine.{signature} FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION knowledge_engine.{signature} TO ke_runtime;
        """)


def _queue_functions() -> None:
    op.execute(f"""
        CREATE FUNCTION knowledge_engine.evaluation_run_dispatch(batch_claim uuid)
        RETURNS SETOF uuid
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            RETURN QUERY
                WITH due AS (
                    SELECT workspace_id, knowledge_base_id, id
                    FROM knowledge_engine.evaluation_runs
                    WHERE ((status = 'queued' AND (retry_at IS NULL
                                OR retry_at <= statement_timestamp()))
                            OR (status = 'running'
                                AND lease_until <= statement_timestamp()))
                        AND available_at <= statement_timestamp()
                        AND (claimed_until IS NULL
                            OR claimed_until <= statement_timestamp())
                    ORDER BY available_at, id LIMIT 20 FOR UPDATE SKIP LOCKED
                )
                UPDATE knowledge_engine.evaluation_runs r SET claim = batch_claim,
                    claimed_until = statement_timestamp() + interval '30 seconds'
                FROM due
                WHERE (r.workspace_id, r.knowledge_base_id, r.id) =
                    (due.workspace_id, due.knowledge_base_id, due.id)
                RETURNING r.id;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.evaluation_run_dispatch_ack(
            run uuid, batch_claim uuid
        )
        RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            -- A lost task message is published again after a minute.
            UPDATE knowledge_engine.evaluation_runs SET claim = NULL,
                claimed_until = NULL,
                available_at = greatest(
                    available_at, statement_timestamp() + interval '1 minute')
            WHERE id = run AND claim = batch_claim;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.evaluation_run_claim(run uuid, token uuid)
        RETURNS jsonb
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE work knowledge_engine.evaluation_runs;
        BEGIN
            IF token IS NULL THEN
                RAISE EXCEPTION 'Invalid lease' USING ERRCODE = '22023';
            END IF;
            -- Retries wait for their backoff, even if a message arrives early.
            SELECT * INTO work FROM knowledge_engine.evaluation_runs
                WHERE id = run AND ((
                    status = 'queued'
                    AND (retry_at IS NULL OR retry_at <= statement_timestamp())
                ) OR (
                    status = 'running' AND lease_until <= statement_timestamp()))
                FOR UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF work.attempts >= {MAX_ATTEMPTS} THEN
                UPDATE knowledge_engine.evaluation_runs SET status = 'failed',
                    lease = NULL, lease_until = NULL, claim = NULL,
                    claimed_until = NULL, error_code = 'attempts_exhausted',
                    finished_at = statement_timestamp()
                WHERE id = run;
                RETURN NULL;
            END IF;
            UPDATE knowledge_engine.evaluation_runs SET status = 'running',
                lease = token,
                lease_until = statement_timestamp() + interval '{LEASE}',
                available_at = statement_timestamp() + interval '{LEASE}',
                attempts = attempts + 1, retry_at = NULL,
                started_at = coalesce(started_at, statement_timestamp())
            WHERE id = run;
            RETURN jsonb_build_object(
                'workspace_id', work.workspace_id,
                'knowledge_base_id', work.knowledge_base_id,
                'dataset_id', work.dataset_id,
                'dataset_version', work.dataset_version,
                'configurations', work.configurations,
                'requested_by', work.requested_by,
                'service_account_id', work.service_account_id,
                'service_key_id', work.service_key_id
            );
        END;
        $$;

        CREATE FUNCTION knowledge_engine.evaluation_run_finish(
            run uuid, token uuid, saved_report uuid, failure text, retry boolean
        )
        RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        DECLARE work knowledge_engine.evaluation_runs;
        BEGIN
            IF (saved_report IS NULL) = (failure IS NULL) THEN
                RAISE EXCEPTION 'Give a report or a failure'
                    USING ERRCODE = '22023';
            END IF;
            -- Fencing: only the holder of an unexpired lease may finish.
            SELECT * INTO work FROM knowledge_engine.evaluation_runs
                WHERE id = run AND status = 'running' AND lease = token
                    AND lease_until > statement_timestamp()
                FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            IF saved_report IS NOT NULL THEN
                IF NOT EXISTS (
                    SELECT FROM knowledge_engine.evaluation_reports e
                    WHERE e.workspace_id = work.workspace_id
                        AND e.knowledge_base_id = work.knowledge_base_id
                        AND e.id = saved_report
                        AND e.dataset_id = work.dataset_id
                        AND e.dataset_version = work.dataset_version
                ) THEN
                    RAISE EXCEPTION 'Report does not belong to the run'
                        USING ERRCODE = 'KE409';
                END IF;
                UPDATE knowledge_engine.evaluation_runs SET status = 'succeeded',
                    lease = NULL, lease_until = NULL, report_id = saved_report,
                    finished_at = statement_timestamp()
                WHERE id = run;
            ELSIF retry AND work.attempts < {MAX_ATTEMPTS} THEN
                UPDATE knowledge_engine.evaluation_runs SET status = 'queued',
                    lease = NULL, lease_until = NULL,
                    retry_at = statement_timestamp()
                        + work.attempts * interval '30 seconds',
                    available_at = statement_timestamp()
                        + work.attempts * interval '30 seconds'
                WHERE id = run;
            ELSE
                UPDATE knowledge_engine.evaluation_runs SET status = 'failed',
                    lease = NULL, lease_until = NULL, error_code = failure,
                    finished_at = statement_timestamp()
                WHERE id = run;
            END IF;
            RETURN true;
        END;
        $$;
    """)


def downgrade() -> None:
    for signature in _FUNCTIONS:
        op.execute(f"DROP FUNCTION knowledge_engine.{signature}")
    op.execute("DROP TABLE knowledge_engine.evaluation_runs")
