# Knowledge bases API

Use a human access token in the Bearer header. Every operation selects a
workspace from the URL and uses the caller’s current membership. A service
key with the `knowledge_bases:read` scope can use the read operations on
its own workspace. Adding `knowledge_bases:write` lets it create knowledge
bases and change their metadata, retrieval settings, and indexing profile,
so an integration can onboard a tenant without a person. Only humans with
the delete permission can delete a knowledge base.
 
| Action | Owner | Admin | Editor | Viewer |
| --- | --- | --- | --- | --- |
| List and read knowledge bases, settings, and profile history | Yes | Yes | Yes | Yes |
| Create a knowledge base | Yes | Yes | Yes | |
| Update metadata, retrieval settings, or current indexing profile | Yes | Yes | Yes | |
| Delete a knowledge base | Yes | Yes | | |

## Routes

Paths start at `/v1/workspaces/{workspace_id}/knowledge-bases`.

| Method and suffix | Request | Success |
| --- | --- | --- |
| `GET` collection | Optional `limit` and UUID `after` | 200 page |
| `POST` collection | Name, description, and initial settings | 201 knowledge base |
| `GET /{kb_id}` | | 200 knowledge base |
| `PATCH /{kb_id}` | At least one of `name` or `description` | 200 knowledge base |
| `DELETE /{kb_id}` | | 204 |
| `GET /{kb_id}/retrieval-config` | | 200 retrieval settings |
| `PUT /{kb_id}/retrieval-config` | `top_k`, optional `ranking_mode`, `strategy`, and `query_rewrite` | 200 retrieval settings |
| `GET /{kb_id}/indexing-config` | | 200 current indexing profile |
| `PUT /{kb_id}/indexing-config` | `expected_version` and complete indexing settings | 200 new indexing profile |
| `GET /{kb_id}/indexing-profiles` | Optional `limit` and integer `after` | 200 profile page |
| `GET /{kb_id}/indexing-profiles/{version}` | | 200 historical indexing profile |

Pages return `items` and `next_cursor`. Set `after` to the previous
page's cursor to continue. The default limit is 50, maximum 100.
Collections sort by knowledge-base UUID and history sorts by ascending
version.

## Request bodies and settings

Create a knowledge base with a name of 1–120 characters and an optional
description of up to 1,000 characters. Use null to clear a description.
A knowledge base starts at indexing version 1.

```json
{
  "name": "Acme handbook",
  "description": "Internal reference",
  "indexing_config": {
    "embedding_model_id": "portable-encoder",
    "embedding_model_revision": "2026-a",
    "embedding_dimensions": 384,
    "chunk_size": 256,
    "chunk_overlap": 32,
    "chunk_unit": "tokens"
  },
  "retrieval_config": {"top_k": 10}
}
```

Model ID and revision are provider-neutral identifiers, each 1–255
characters. Dimensions range from 1 to 65,536. `chunk_unit` is `tokens`
(the default) or `characters` and sets the unit for chunk size and overlap.
Token chunks need the model's own tokenizer. Character chunks split at
paragraph, line, sentence, and word boundaries and work with any model.
Chunk size ranges from 1 to 8,192, and overlap must be nonnegative and
smaller than chunk size. Changing the unit means publishing a new profile
and reindexing. Retrieval `top_k`
ranges from 1 to 100 and defaults to 10 on creation. Ranking defaults to
`dense` and can be set to `reranked`. Updates that supply only `top_k`
preserve the current ranking mode. See the [retrieval API](retrieval.md).

An indexing profile response contains `workspace_id`, `knowledge_base_id`,
`version`, `config`, and `created_at`. PUT to `indexing-config` takes the
complete inner indexing settings plus `expected_version`. It stores a
new immutable version and makes it current. The knowledge base response
reports that version in `current_indexing_version`. Updating retrieval
settings leaves the indexing configuration and history intact.

The current profile is the requested indexing configuration. Document upload and reindex pin an indexing profile for each job. See the
[documents API](documents.md) for executable profile requirements.

## Errors and deletion

Missing or invalid credentials return 401. A valid service key receives
403 for writes or missing scopes on its own workspace and 404 for a foreign
workspace. Provisioning
credentials are only valid on provisioning routes.

A human without the required role receives 403 for a visible resource.
Unknown or cross-workspace workspace, knowledge-base, and version IDs
return 404. A stale `expected_version` returns 409, and invalid request
fields return 422.

Deleting an empty knowledge base permanently deletes its indexing profile
history in the same transaction. The API returns 409 while any document or
pending document cleanup still belongs to the knowledge base.

Retrieval strategy (`dense`, `lexical`, or `hybrid`), reranking mode, and
query rewriting (`none` or `ollama`) are independent. Defaults are dense
retrieval, dense ranking mode, and no rewrite. Updating only `top_k`
preserves all three selections. Each request can override them.
