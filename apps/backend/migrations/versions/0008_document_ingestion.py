"""Workspace-scoped source documents, durable jobs, and fenced generations."""
# ruff: noqa: E501

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE knowledge_engine.documents (
            id uuid PRIMARY KEY,
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            filename text NOT NULL CHECK (length(filename) BETWEEN 1 AND 255),
            content_type text NOT NULL
                CHECK (content_type IN ('text/plain', 'application/pdf')),
            content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
            byte_size bigint NOT NULL CHECK (byte_size > 0),
            upload_key text NOT NULL CHECK (length(upload_key) BETWEEN 1 AND 200),
            upload_version integer NOT NULL,
            UNIQUE (workspace_id, knowledge_base_id, upload_key),
            FOREIGN KEY (workspace_id, knowledge_base_id, upload_version)
                REFERENCES knowledge_engine.knowledge_base_indexing_profiles(
                    workspace_id, knowledge_base_id, version
                ),
            state text NOT NULL DEFAULT 'staging'
                CHECK (state IN ('staging', 'queued', 'processing', 'ready', 'failed')),
            current_generation uuid,
            deleted_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            UNIQUE (workspace_id, knowledge_base_id, id),
            FOREIGN KEY (workspace_id, knowledge_base_id)
                REFERENCES knowledge_engine.knowledge_bases(workspace_id, id)
        );
        CREATE UNIQUE INDEX documents_active_content_unique
            ON knowledge_engine.documents(workspace_id, knowledge_base_id, content_sha256)
            WHERE deleted_at IS NULL;
        CREATE INDEX documents_scope_id_idx ON knowledge_engine.documents
            (workspace_id, knowledge_base_id, id) WHERE deleted_at IS NULL;

        CREATE TABLE knowledge_engine.ingestion_jobs (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            document_id uuid NOT NULL,
            indexing_version integer,
            kind text NOT NULL CHECK (kind IN ('index', 'delete')),
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
            attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            lease uuid,
            lease_until timestamptz,
            error_code text,
            reindex_key text CHECK (length(reindex_key) BETWEEN 1 AND 200),
            UNIQUE (workspace_id, knowledge_base_id, reindex_key),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            UNIQUE (workspace_id, knowledge_base_id, document_id, id),
            UNIQUE (workspace_id, knowledge_base_id, document_id, id, indexing_version),
            FOREIGN KEY (workspace_id, knowledge_base_id, document_id)
                REFERENCES knowledge_engine.documents(workspace_id, knowledge_base_id, id),
            FOREIGN KEY (workspace_id, knowledge_base_id, indexing_version)
                REFERENCES knowledge_engine.knowledge_base_indexing_profiles(
                    workspace_id, knowledge_base_id, version
                ),
            CHECK ((kind = 'index') = (indexing_version IS NOT NULL)),
            CHECK ((status = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL))
        );
        CREATE UNIQUE INDEX ingestion_one_open_job ON knowledge_engine.ingestion_jobs
            (workspace_id, knowledge_base_id, document_id)
            WHERE status IN ('queued', 'running');
        CREATE INDEX ingestion_job_lease_idx ON knowledge_engine.ingestion_jobs(lease_until)
            WHERE status = 'running';

        ALTER TABLE knowledge_engine.documents ADD CONSTRAINT document_generation_scope_fk
            FOREIGN KEY (workspace_id, knowledge_base_id, id, current_generation)
            REFERENCES knowledge_engine.ingestion_jobs(
                workspace_id, knowledge_base_id, document_id, id
            ) DEFERRABLE INITIALLY DEFERRED;
        ALTER TABLE knowledge_engine.knowledge_base_indexing_profiles
            ADD CONSTRAINT ingestion_profile_dimensions_unique
            UNIQUE (workspace_id, knowledge_base_id, version, embedding_dimensions);

        CREATE TABLE knowledge_engine.document_chunks (
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            document_id uuid NOT NULL,
            generation_id uuid NOT NULL,
            indexing_version integer NOT NULL,
            ordinal integer NOT NULL CHECK (ordinal >= 0),
            content text NOT NULL CHECK (length(content) BETWEEN 1 AND 100000),
            embedding_dimensions integer NOT NULL,
            embedding public.vector NOT NULL,
            PRIMARY KEY (workspace_id, knowledge_base_id, document_id, generation_id, ordinal),
            FOREIGN KEY (
                workspace_id, knowledge_base_id, document_id, generation_id, indexing_version
            ) REFERENCES knowledge_engine.ingestion_jobs (
                workspace_id, knowledge_base_id, document_id, id, indexing_version
            ),
            FOREIGN KEY (workspace_id, knowledge_base_id, indexing_version, embedding_dimensions)
                REFERENCES knowledge_engine.knowledge_base_indexing_profiles(
                    workspace_id, knowledge_base_id, version, embedding_dimensions
                ),
            CHECK (public.vector_dims(embedding) = embedding_dimensions)
        );

        CREATE TABLE knowledge_engine.ingestion_outbox (
            job_id uuid PRIMARY KEY REFERENCES knowledge_engine.ingestion_jobs(id)
                ON DELETE CASCADE,
            available_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            claim uuid,
            claimed_until timestamptz,
            CHECK ((claim IS NULL) = (claimed_until IS NULL))
        );
        CREATE INDEX ingestion_outbox_ready_idx ON knowledge_engine.ingestion_outbox
            (available_at, job_id);
    """)
    _policies()
    _api_functions()
    _worker_functions()


def _policies() -> None:
    for table in ("documents", "ingestion_jobs", "document_chunks", "ingestion_outbox"):
        op.execute(f"""
            REVOKE ALL ON knowledge_engine.{table} FROM PUBLIC, ke_runtime;
            ALTER TABLE knowledge_engine.{table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE knowledge_engine.{table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY {table}_operator ON knowledge_engine.{table}
                FOR ALL TO ke_migrate USING (true) WITH CHECK (true);
        """)
    op.execute("""
        GRANT SELECT (
            id, workspace_id, knowledge_base_id, filename, content_type, byte_size, state,
            current_generation, created_at, updated_at
        ) ON knowledge_engine.documents TO ke_runtime;
        GRANT SELECT (
            id, workspace_id, knowledge_base_id, document_id, indexing_version, kind,
            status, attempts, error_code, created_at, updated_at
        ) ON knowledge_engine.ingestion_jobs TO ke_runtime;
        CREATE POLICY documents_read ON knowledge_engine.documents FOR SELECT TO ke_runtime
            USING (
                state <> 'staging' AND deleted_at IS NULL
                AND knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id), 'knowledge_bases:read'
                )
            );
        CREATE POLICY ingestion_jobs_read ON knowledge_engine.ingestion_jobs
            FOR SELECT TO ke_runtime USING (
                knowledge_engine.workspace_permission_allows(
                    knowledge_engine.workspace_role(workspace_id), 'knowledge_bases:read'
                ) AND EXISTS (
                    SELECT FROM knowledge_engine.documents d
                    WHERE d.workspace_id = ingestion_jobs.workspace_id
                        AND d.knowledge_base_id = ingestion_jobs.knowledge_base_id
                        AND d.id = ingestion_jobs.document_id
                )
            );
    """)


def _function(signature: str, result: str, body: str, role: str | None = None) -> None:
    name, parameters = signature.rstrip(")").split("(")
    types = ", ".join(part.strip().split(" ")[-1] for part in parameters.split(","))
    exact = f"knowledge_engine.{name}({types})"
    op.execute(f"""
        CREATE FUNCTION knowledge_engine.{signature} RETURNS {result}
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $body$ {body} $body$;
        REVOKE ALL ON FUNCTION {exact} FROM PUBLIC;
    """)
    if role == "ke_ingestion_worker":
        op.execute(f"""
            DO $grant$ BEGIN
                IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'ke_ingestion_worker') THEN
                    GRANT EXECUTE ON FUNCTION {exact} TO ke_ingestion_worker;
                END IF;
            END $grant$;
        """)
    elif role is not None:
        op.execute(f"GRANT EXECUTE ON FUNCTION {exact} TO {role}")


def _api_functions() -> None:
    _function(
        "ingestion_require_write(w uuid, k uuid)",
        "integer",
        """
        DECLARE v integer;
        BEGIN
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(w), 'knowledge_bases:read'), false) THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Resource not found';
            END IF;
            SELECT current_indexing_version INTO v FROM knowledge_engine.knowledge_bases
                WHERE workspace_id = w AND id = k;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Resource not found';
            END IF;
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_write_role(w, NULL, 'knowledge_bases:update'),
                'knowledge_bases:update'), false) THEN
                RAISE EXCEPTION USING ERRCODE = 'KE403', MESSAGE = 'Forbidden';
            END IF;
            SELECT current_indexing_version INTO v FROM knowledge_engine.knowledge_bases
                WHERE workspace_id = w AND id = k;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Resource not found';
            END IF;
            RETURN v;
        END;
    """,
    )
    _function(
        "ingestion_upload_replay(w uuid, k uuid, request_key text, digest text, "
        "n text, media text)",
        "jsonb",
        """
        DECLARE doc knowledge_engine.documents; original_job uuid;
        BEGIN
            PERFORM knowledge_engine.ingestion_require_write(w, k);
            SELECT * INTO doc FROM knowledge_engine.documents
                WHERE workspace_id = w AND knowledge_base_id = k AND upload_key = request_key
                    AND deleted_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF (doc.content_sha256, doc.filename, doc.content_type) <> (digest, n, media) THEN
                RAISE EXCEPTION USING ERRCODE = 'KE409', MESSAGE = 'Upload request changed';
            END IF;
            SELECT id INTO original_job FROM knowledge_engine.ingestion_jobs
                WHERE document_id = doc.id AND kind = 'index' AND reindex_key IS NULL;
            RETURN jsonb_build_object('document_id', doc.id, 'job_id', original_job,
                                      'version', doc.upload_version);
        END;
    """,
        "ke_runtime",
    )
    _function(
        "ingestion_reserve(w uuid, k uuid, d uuid, n text, media text, digest text, "
        "size_bytes bigint, expected integer, request_key text)",
        "jsonb",
        """
        DECLARE prior jsonb; current_version integer;
        BEGIN
            current_version := knowledge_engine.ingestion_require_write(w, k);
            prior := knowledge_engine.ingestion_upload_replay(w, k, request_key, digest, n, media);
            IF prior IS NOT NULL THEN RETURN prior; END IF;
            IF current_version <> expected THEN
                RAISE EXCEPTION USING ERRCODE = 'KE409', MESSAGE = 'Indexing profile changed';
            END IF;
            INSERT INTO knowledge_engine.documents
                (id, workspace_id, knowledge_base_id, filename, content_type,
                 content_sha256, byte_size, upload_key, upload_version)
                VALUES (d, w, k, n, media, digest, size_bytes, request_key, expected);
            RETURN jsonb_build_object('document_id', d, 'job_id', NULL, 'version', expected);
        EXCEPTION WHEN unique_violation THEN
            RAISE EXCEPTION USING ERRCODE = 'KE409', MESSAGE = 'Duplicate document';
        END;
    """,
        "ke_runtime",
    )
    _function(
        "ingestion_reindex_replay(w uuid, k uuid, d uuid, request_key text)",
        "uuid",
        """
        DECLARE previous_job record;
        BEGIN
            PERFORM knowledge_engine.ingestion_require_write(w, k);
            SELECT id, document_id INTO previous_job FROM knowledge_engine.ingestion_jobs
                WHERE workspace_id = w AND knowledge_base_id = k AND reindex_key = request_key;
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF previous_job.document_id <> d THEN
                RAISE EXCEPTION USING ERRCODE = 'KE409', MESSAGE = 'Reindex request changed';
            END IF;
            PERFORM FROM knowledge_engine.documents
                WHERE id = d AND workspace_id = w AND knowledge_base_id = k
                    AND deleted_at IS NULL;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Document not found';
            END IF;
            RETURN previous_job.id;
        END;
    """,
        "ke_runtime",
    )
    _function(
        "ingestion_queue(w uuid, k uuid, d uuid, expected integer, request_key text)",
        "uuid",
        """
        DECLARE doc knowledge_engine.documents; new_job uuid; current_version integer;
        BEGIN
            current_version := knowledge_engine.ingestion_require_write(w, k);
            SELECT * INTO doc FROM knowledge_engine.documents
                WHERE id = d AND workspace_id = w AND knowledge_base_id = k
                    AND deleted_at IS NULL
                FOR UPDATE;
            IF NOT FOUND OR (request_key IS NOT NULL AND doc.state = 'staging') THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Document not found';
            END IF;
            IF request_key IS NULL THEN
                SELECT id INTO new_job FROM knowledge_engine.ingestion_jobs
                    WHERE document_id = d AND kind = 'index' AND reindex_key IS NULL;
                IF FOUND THEN RETURN new_job; END IF;
                expected := doc.upload_version;
            ELSE
                new_job := knowledge_engine.ingestion_reindex_replay(w, k, d, request_key);
                IF new_job IS NOT NULL THEN RETURN new_job; END IF;
                IF current_version <> expected THEN
                    RAISE EXCEPTION USING ERRCODE = 'KE409', MESSAGE = 'Indexing profile changed';
                END IF;
            END IF;
            INSERT INTO knowledge_engine.ingestion_jobs
                (workspace_id, knowledge_base_id, document_id, indexing_version, kind, reindex_key)
                VALUES (w, k, d, expected, 'index', request_key) RETURNING id INTO new_job;
            INSERT INTO knowledge_engine.ingestion_outbox (job_id) VALUES (new_job);
            UPDATE knowledge_engine.documents SET state = 'queued',
                updated_at = statement_timestamp() WHERE id = d;
            RETURN new_job;
        EXCEPTION WHEN unique_violation THEN
            RAISE EXCEPTION USING ERRCODE = 'KE409', MESSAGE = 'Document processing';
        END;
    """,
        "ke_runtime",
    )
    _function(
        "ingestion_tombstone(w uuid, k uuid, d uuid, staged boolean)",
        "uuid",
        """
        DECLARE new_job uuid;
        BEGIN
            PERFORM FROM knowledge_engine.documents
                WHERE id = d AND workspace_id = w AND knowledge_base_id = k
                    AND (state = 'staging') = staged AND deleted_at IS NULL
                FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'KE404', MESSAGE = 'Document not found';
            END IF;
            UPDATE knowledge_engine.documents SET deleted_at = statement_timestamp(),
                updated_at = statement_timestamp() WHERE id = d;
            DELETE FROM knowledge_engine.ingestion_outbox o USING knowledge_engine.ingestion_jobs j
                WHERE o.job_id = j.id AND j.document_id = d;
            UPDATE knowledge_engine.ingestion_jobs SET status = 'cancelled', lease = NULL,
                lease_until = NULL, updated_at = statement_timestamp()
                WHERE document_id = d AND status IN ('queued', 'running');
            INSERT INTO knowledge_engine.ingestion_jobs
                (workspace_id, knowledge_base_id, document_id, kind)
                VALUES (w, k, d, 'delete') RETURNING id INTO new_job;
            INSERT INTO knowledge_engine.ingestion_outbox (job_id) VALUES (new_job);
            RETURN new_job;
        END;
    """,
    )
    _function(
        "ingestion_delete(w uuid, k uuid, d uuid, staged boolean)",
        "void",
        """
        BEGIN
            PERFORM knowledge_engine.ingestion_require_write(w, k);
            PERFORM knowledge_engine.ingestion_tombstone(w, k, d, staged);
        END;
    """,
        "ke_runtime",
    )


def _worker_functions() -> None:
    worker = "ke_ingestion_worker"
    _function(
        "ingestion_dispatch(batch_claim uuid)",
        "SETOF uuid",
        """
        DECLARE stale record;
        BEGIN
            FOR stale IN
                SELECT workspace_id, knowledge_base_id, id FROM knowledge_engine.documents
                WHERE state = 'staging' AND deleted_at IS NULL
                    AND created_at < statement_timestamp() - interval '30 minutes'
                LIMIT 20 FOR UPDATE SKIP LOCKED
            LOOP
                PERFORM knowledge_engine.ingestion_tombstone(
                    stale.workspace_id, stale.knowledge_base_id, stale.id, true);
            END LOOP;
            RETURN QUERY
                WITH due AS (
                    SELECT job_id FROM knowledge_engine.ingestion_outbox
                    WHERE available_at <= statement_timestamp()
                        AND (claimed_until IS NULL OR claimed_until <= statement_timestamp())
                    ORDER BY available_at, job_id LIMIT 20 FOR UPDATE SKIP LOCKED
                )
                UPDATE knowledge_engine.ingestion_outbox o SET claim = batch_claim,
                    claimed_until = statement_timestamp() + interval '30 seconds'
                FROM due WHERE o.job_id = due.job_id RETURNING o.job_id;
        END;
    """,
        worker,
    )
    _function(
        "ingestion_dispatch_ack(j uuid, batch_claim uuid)",
        "void",
        """
        BEGIN
            UPDATE knowledge_engine.ingestion_outbox SET claim = NULL, claimed_until = NULL,
                available_at = greatest(available_at, statement_timestamp() + interval '1 minute')
                WHERE job_id = j AND claim = batch_claim;
        END;
    """,
        worker,
    )
    _function(
        "ingestion_claim(j uuid, token uuid)",
        "jsonb",
        """
        DECLARE doc knowledge_engine.documents; work knowledge_engine.ingestion_jobs;
        BEGIN
            SELECT d.* INTO doc FROM knowledge_engine.documents d
                JOIN knowledge_engine.ingestion_jobs q ON q.document_id = d.id
                WHERE q.id = j FOR UPDATE OF d;
            IF NOT FOUND THEN RETURN NULL; END IF;
            SELECT * INTO work FROM knowledge_engine.ingestion_jobs WHERE id = j
                AND (status = 'queued' OR (
                    status = 'running' AND lease_until <= statement_timestamp()))
                FOR UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;
            IF work.kind = 'index' AND work.attempts >= 5 THEN
                UPDATE knowledge_engine.ingestion_jobs SET status = 'failed', lease = NULL,
                    lease_until = NULL, error_code = 'attempts_exhausted',
                    updated_at = statement_timestamp() WHERE id = j;
                UPDATE knowledge_engine.documents SET state = 'failed',
                    updated_at = statement_timestamp() WHERE id = doc.id;
                DELETE FROM knowledge_engine.ingestion_outbox WHERE job_id = j;
                RETURN NULL;
            END IF;
            UPDATE knowledge_engine.ingestion_jobs SET status = 'running', lease = token,
                lease_until = statement_timestamp() + interval '10 minutes',
                attempts = attempts + 1, updated_at = statement_timestamp() WHERE id = j;
            UPDATE knowledge_engine.ingestion_outbox SET
                available_at = statement_timestamp() + interval '10 minutes'
                WHERE job_id = j;
            IF work.kind = 'index' THEN
                UPDATE knowledge_engine.documents SET state = 'processing',
                    updated_at = statement_timestamp() WHERE id = doc.id;
            END IF;
            RETURN jsonb_build_object(
                'kind', work.kind, 'workspace_id', doc.workspace_id,
                'knowledge_base_id', doc.knowledge_base_id, 'document_id', doc.id,
                'content_type', doc.content_type, 'content_sha256', doc.content_sha256,
                'byte_size', doc.byte_size, 'profile', (
                    SELECT to_jsonb(p) FROM knowledge_engine.knowledge_base_indexing_profiles p
                    WHERE p.workspace_id = doc.workspace_id AND p.knowledge_base_id =
                        doc.knowledge_base_id AND p.version = work.indexing_version
                ));
        END;
    """,
        worker,
    )
    _function(
        "ingestion_finish(j uuid, token uuid, chunks jsonb, failure text, retry boolean)",
        "boolean",
        """
        DECLARE doc knowledge_engine.documents; work knowledge_engine.ingestion_jobs;
        BEGIN
            SELECT d.* INTO doc FROM knowledge_engine.documents d
                JOIN knowledge_engine.ingestion_jobs q ON q.document_id = d.id
                WHERE q.id = j FOR UPDATE OF d;
            IF NOT FOUND THEN RETURN false; END IF;
            SELECT * INTO work FROM knowledge_engine.ingestion_jobs WHERE id = j
                AND status = 'running' AND lease = token
                AND lease_until > statement_timestamp() FOR UPDATE;
            IF NOT FOUND OR ((doc.deleted_at IS NULL) <> (work.kind = 'index')) THEN
                RETURN false;
            END IF;
            IF failure IS NOT NULL THEN
                IF failure NOT IN ('source_unavailable', 'invalid_source', 'model_unavailable',
                                   'processing_failed') THEN
                    RAISE EXCEPTION 'Unknown ingestion failure code';
                END IF;
                IF work.kind = 'delete' OR (retry AND work.attempts < 5) THEN
                    UPDATE knowledge_engine.ingestion_jobs SET status = 'queued', lease = NULL,
                        lease_until = NULL, error_code = failure, updated_at = statement_timestamp()
                        WHERE id = j;
                    UPDATE knowledge_engine.ingestion_outbox SET claim = NULL, claimed_until = NULL,
                        available_at = statement_timestamp() + interval '1 minute'
                        WHERE job_id = j;
                    IF work.kind = 'index' THEN
                        UPDATE knowledge_engine.documents SET state = 'queued',
                            updated_at = statement_timestamp() WHERE id = doc.id;
                    END IF;
                ELSE
                    UPDATE knowledge_engine.ingestion_jobs SET status = 'failed', lease = NULL,
                        lease_until = NULL, error_code = failure, updated_at = statement_timestamp()
                        WHERE id = j;
                    UPDATE knowledge_engine.documents SET state = 'failed',
                        updated_at = statement_timestamp() WHERE id = doc.id;
                    DELETE FROM knowledge_engine.ingestion_outbox WHERE job_id = j;
                END IF;
            ELSIF work.kind = 'delete' THEN
                UPDATE knowledge_engine.documents SET current_generation = NULL WHERE id = doc.id;
                DELETE FROM knowledge_engine.document_chunks WHERE document_id = doc.id;
                DELETE FROM knowledge_engine.ingestion_jobs WHERE document_id = doc.id;
                DELETE FROM knowledge_engine.documents WHERE id = doc.id;
            ELSE
                IF chunks IS NULL OR jsonb_array_length(chunks) NOT BETWEEN 1 AND 2048 THEN
                    RAISE EXCEPTION 'Invalid ingestion chunk count';
                END IF;
                INSERT INTO knowledge_engine.document_chunks (
                    workspace_id, knowledge_base_id, document_id, generation_id,
                    indexing_version, ordinal, content, embedding_dimensions, embedding
                )
                SELECT doc.workspace_id, doc.knowledge_base_id, doc.id, j,
                    work.indexing_version, position - 1, item->>'content',
                    jsonb_array_length(item->'embedding'), (item->>'embedding')::public.vector
                FROM jsonb_array_elements(chunks) WITH ORDINALITY AS batch(item, position);
                UPDATE knowledge_engine.documents SET state = 'ready', current_generation = j,
                    updated_at = statement_timestamp() WHERE id = doc.id;
                DELETE FROM knowledge_engine.document_chunks WHERE document_id = doc.id
                    AND generation_id <> j;
                UPDATE knowledge_engine.ingestion_jobs SET status = 'succeeded', lease = NULL,
                    lease_until = NULL, error_code = NULL, updated_at = statement_timestamp()
                    WHERE id = j;
                DELETE FROM knowledge_engine.ingestion_outbox WHERE job_id = j;
            END IF;
            RETURN true;
        END;
    """,
        worker,
    )


def downgrade() -> None:
    op.execute("""
        DO $guard$ BEGIN
            IF EXISTS (SELECT FROM knowledge_engine.documents) THEN
                RAISE EXCEPTION 'Process deletion for all source documents before downgrade';
            END IF;
        END $guard$;
        DROP FUNCTION knowledge_engine.ingestion_finish(uuid, uuid, jsonb, text, boolean);
        DROP FUNCTION knowledge_engine.ingestion_claim(uuid, uuid);
        DROP FUNCTION knowledge_engine.ingestion_dispatch_ack(uuid, uuid);
        DROP FUNCTION knowledge_engine.ingestion_dispatch(uuid);
        DROP FUNCTION knowledge_engine.ingestion_delete(uuid, uuid, uuid, boolean);
        DROP FUNCTION knowledge_engine.ingestion_tombstone(uuid, uuid, uuid, boolean);
        DROP FUNCTION knowledge_engine.ingestion_queue(uuid, uuid, uuid, integer, text);
        DROP FUNCTION knowledge_engine.ingestion_reserve(
            uuid, uuid, uuid, text, text, text, bigint, integer, text);
        DROP FUNCTION knowledge_engine.ingestion_upload_replay(
            uuid, uuid, text, text, text, text);
        DROP FUNCTION knowledge_engine.ingestion_reindex_replay(uuid, uuid, uuid, text);
        DROP FUNCTION knowledge_engine.ingestion_require_write(uuid, uuid);
        DROP TABLE knowledge_engine.ingestion_outbox, knowledge_engine.document_chunks;
        ALTER TABLE knowledge_engine.documents DROP CONSTRAINT document_generation_scope_fk;
        DROP TABLE knowledge_engine.ingestion_jobs, knowledge_engine.documents;
        ALTER TABLE knowledge_engine.knowledge_base_indexing_profiles
            DROP CONSTRAINT ingestion_profile_dimensions_unique;
    """)
