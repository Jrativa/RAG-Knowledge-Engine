"""Add scoped datasets, immutable versions and evaluation reports."""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_TABLES = ("evaluation_datasets", "evaluation_dataset_versions", "evaluation_reports")
_FUNCTIONS = (
    "evaluation_corpus(uuid, uuid, uuid[], boolean)",
    "evaluation_context(uuid, uuid, uuid[])",
)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE knowledge_engine.evaluation_datasets (
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            PRIMARY KEY (workspace_id, knowledge_base_id, id),
            FOREIGN KEY (workspace_id, knowledge_base_id)
                REFERENCES knowledge_engine.knowledge_bases(workspace_id, id)
                ON DELETE CASCADE
        );

        CREATE TABLE knowledge_engine.evaluation_dataset_versions (
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            dataset_id uuid NOT NULL,
            version integer NOT NULL CHECK (version >= 1),
            digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
            corpus jsonb NOT NULL CHECK (jsonb_typeof(corpus) = 'array'),
            cases jsonb NOT NULL CHECK (jsonb_typeof(cases) = 'array'),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            PRIMARY KEY (workspace_id, knowledge_base_id, dataset_id, version),
            FOREIGN KEY (workspace_id, knowledge_base_id, dataset_id)
                REFERENCES knowledge_engine.evaluation_datasets
                ON DELETE CASCADE
        );

        CREATE TABLE knowledge_engine.evaluation_reports (
            workspace_id uuid NOT NULL,
            knowledge_base_id uuid NOT NULL,
            id uuid NOT NULL DEFAULT gen_random_uuid(),
            dataset_id uuid NOT NULL,
            dataset_version integer NOT NULL,
            report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object'),
            created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
            PRIMARY KEY (workspace_id, knowledge_base_id, id),
            FOREIGN KEY (workspace_id, knowledge_base_id, dataset_id, dataset_version)
                REFERENCES knowledge_engine.evaluation_dataset_versions
                ON DELETE CASCADE
        );
        CREATE INDEX evaluation_reports_version_idx
            ON knowledge_engine.evaluation_reports
            (workspace_id, knowledge_base_id, dataset_id, dataset_version);
    """)
    for table in _TABLES:
        op.execute(f"""
            REVOKE ALL ON knowledge_engine.{table} FROM PUBLIC, ke_runtime;
            ALTER TABLE knowledge_engine.{table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE knowledge_engine.{table} FORCE ROW LEVEL SECURITY;
            GRANT SELECT, INSERT ON knowledge_engine.{table} TO ke_runtime;
            CREATE POLICY {table}_owner_read ON knowledge_engine.{table}
                FOR SELECT TO ke_migrate USING (true);
            CREATE POLICY {table}_read ON knowledge_engine.{table}
                FOR SELECT TO ke_runtime USING (
                    knowledge_engine.workspace_permission_allows(
                        knowledge_engine.workspace_role(workspace_id),
                        'knowledge_bases:read'
                    )
                );
            CREATE POLICY {table}_insert ON knowledge_engine.{table}
                FOR INSERT TO ke_runtime WITH CHECK (
                    knowledge_engine.workspace_write_role(
                        workspace_id, NULL, 'knowledge_bases:update'
                    ) IS NOT NULL
                );
        """)
    _create_readers()
    for signature in _FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION knowledge_engine.{signature} FROM PUBLIC")
        op.execute(
            f"GRANT EXECUTE ON FUNCTION knowledge_engine.{signature} TO ke_runtime"
        )


def _create_readers() -> None:
    op.execute("""
        CREATE FUNCTION knowledge_engine.evaluation_corpus(
            scope_id uuid, kb_id uuid, docs uuid[], lock_corpus boolean
        )
        RETURNS TABLE (document_id uuid, generation_id uuid, indexing_version integer)
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:read'
            ), false) OR NOT EXISTS (
                SELECT FROM knowledge_engine.knowledge_bases b
                WHERE b.workspace_id = scope_id AND b.id = kb_id
            ) THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            IF docs IS NULL OR cardinality(docs) NOT BETWEEN 1 AND 100 THEN
                RAISE EXCEPTION 'Invalid corpus' USING ERRCODE = '22023';
            END IF;
            IF lock_corpus THEN
                IF knowledge_engine.workspace_write_role(
                    scope_id, NULL, 'knowledge_bases:update'
                ) IS NULL THEN
                    RAISE EXCEPTION 'Insufficient permissions' USING ERRCODE = 'KE403';
                END IF;
                PERFORM d.id FROM knowledge_engine.documents d
                    WHERE d.workspace_id = scope_id AND d.knowledge_base_id = kb_id
                    AND d.id = ANY(docs) ORDER BY d.id FOR SHARE;
            END IF;
            RETURN QUERY
                SELECT d.id, j.id, j.indexing_version
                FROM knowledge_engine.documents d
                JOIN knowledge_engine.ingestion_jobs j
                    ON j.workspace_id = d.workspace_id
                    AND j.knowledge_base_id = d.knowledge_base_id
                    AND j.document_id = d.id AND j.id = d.current_generation
                    AND j.kind = 'index' AND j.status = 'succeeded'
                WHERE d.workspace_id = scope_id AND d.knowledge_base_id = kb_id
                    AND d.id = ANY(docs) AND d.deleted_at IS NULL
                ORDER BY d.id;
        END;
        $$;

        CREATE FUNCTION knowledge_engine.evaluation_context(
            scope_id uuid, kb_id uuid, docs uuid[]
        )
        RETURNS TABLE (
            document_id uuid, generation_id uuid, indexing_version integer,
            ordinal integer, filename text, content_type text, content text
        )
        LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $$
        BEGIN
            IF NOT coalesce(knowledge_engine.workspace_permission_allows(
                knowledge_engine.workspace_role(scope_id), 'knowledge_bases:update'
            ), false) OR NOT EXISTS (
                SELECT FROM knowledge_engine.knowledge_bases b
                WHERE b.workspace_id = scope_id AND b.id = kb_id
            ) THEN
                RAISE EXCEPTION 'Resource not found' USING ERRCODE = 'KE404';
            END IF;
            IF docs IS NULL OR cardinality(docs) NOT BETWEEN 1 AND 100 THEN
                RAISE EXCEPTION 'Invalid corpus' USING ERRCODE = '22023';
            END IF;
            RETURN QUERY
                SELECT d.id, c.generation_id, c.indexing_version,
                    c.ordinal, d.filename, d.content_type, left(c.content, 12001)
                FROM knowledge_engine.document_chunks c
                JOIN knowledge_engine.documents d
                    ON d.workspace_id = c.workspace_id
                    AND d.knowledge_base_id = c.knowledge_base_id
                    AND d.id = c.document_id AND d.current_generation = c.generation_id
                JOIN knowledge_engine.ingestion_jobs j
                    ON j.workspace_id = c.workspace_id
                    AND j.knowledge_base_id = c.knowledge_base_id
                    AND j.document_id = c.document_id AND j.id = c.generation_id
                    AND j.indexing_version = c.indexing_version
                    AND j.kind = 'index' AND j.status = 'succeeded'
                WHERE c.workspace_id = scope_id AND c.knowledge_base_id = kb_id
                    AND c.document_id = ANY(docs) AND d.deleted_at IS NULL
                ORDER BY d.id, c.ordinal LIMIT 9;
        END;
        $$;
    """)


def downgrade() -> None:
    for signature in _FUNCTIONS:
        op.execute(f"DROP FUNCTION knowledge_engine.{signature}")
    for table in reversed(_TABLES):
        op.execute(f"DROP TABLE knowledge_engine.{table}")
