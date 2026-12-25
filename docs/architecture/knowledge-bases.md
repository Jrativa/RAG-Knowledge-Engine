# Knowledge base storage and boundaries

A knowledge base belongs to one workspace. Versions describe requested
indexing settings. Retrieval settings change on the knowledge-base record
independently of the version history.

```mermaid
erDiagram
    WORKSPACES ||--o{ KNOWLEDGE_BASES : owns
    KNOWLEDGE_BASES ||--|{ KNOWLEDGE_BASE_INDEXING_PROFILES : contains
    KNOWLEDGE_BASES {
        uuid id PK
        uuid workspace_id FK
        text name
        text description
        integer retrieval_top_k
        integer current_indexing_version FK
        timestamptz created_at
        timestamptz updated_at
    }
    KNOWLEDGE_BASE_INDEXING_PROFILES {
        uuid workspace_id PK,FK
        uuid knowledge_base_id PK,FK
        integer version PK
        text embedding_model_id
        text embedding_model_revision
        integer embedding_dimensions
        integer chunk_size
        integer chunk_overlap
        text chunk_unit
        timestamptz created_at
    }
```

A composite parent key binds every profile to the workspace and
knowledge base. A deferred composite foreign key binds the current
version to an existing profile in that same knowledge base. A database
transaction creates or changes the current pointer together with the
associated profile.

The API reuses transaction-local workspace selection and human membership
checks. Service keys with `knowledge_bases:read` may read both tables in
their bound workspace through the same policies. PostgreSQL forces row-level security on both tables. The runtime
role can read within its authorized scope, update ordinary metadata and
retrieval settings, and perform a permission-checked delete. Narrow
functions handle creation and profile publication. The runtime role
has no direct grant to insert profiles, edit historical versions, or
write the current version column.

See the [API contract](../api/knowledge-bases.md) and
[storage and lifecycle decision](../adr/0007-knowledge-base-profiles.md).
