# Documents API

Use a human Bearer access token. An active workspace member can list
documents and inspect their metadata and jobs. Owner, Admin, and Editor
can also upload, reindex, and delete. A service key for the same
workspace can read documents and jobs with `knowledge_bases:read` and
`documents:read`. Uploading, reindexing, and deleting also require
`documents:write`. A provisioning credential is used only for provisioning.

All routes below begin with
`/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}`.

| Method and suffix | Input | Success |
| --- | --- | --- |
| `POST /documents` | Multipart body with one `file` and an `Idempotency-Key` header | 202 with `document_id` and `job_id` |
| `GET /documents` | Optional `limit` and UUID `after` | 200 with `items` and `next_cursor` |
| `GET /documents/{document_id}` | | 200 with document metadata |
| `GET /jobs/{job_id}` | | 200 with indexing job status |
| `POST /documents/{document_id}/reindex` | `Idempotency-Key` header | 202 with `document_id` and `job_id` |
| `DELETE /documents/{document_id}` | | 204 after the document becomes invisible |

Pages sort by document UUID and default to 50 records, with a maximum of
100. Use the returned `next_cursor` as the next `after` value.

Uploads accept files up to 10 MiB. TXT must decode as UTF-8. PDF must
have a PDF signature and extractable text from up to 100 pages.
Parsing runs asynchronously, so an accepted upload can subsequently
fail. Encrypted PDFs, image-only PDFs, and empty or invalid text fail
with `invalid_source`.

Generate a separate idempotency key for each intended upload or reindex.
A matching request in the same knowledge base returns its original IDs
even after processing or a profile change. Changing the filename, source,
or reindex target with the same key returns 409. Upload and reindex have
separate key namespaces. A byte-for-byte duplicate of an active document
with a different key returns 409. Cleanup removes the deleted document's
idempotency history, so clients should stop replaying it after deletion.

Document metadata includes filename, media type, byte size, timestamps,
state, and the UUID of its current successful generation when available.
A job reports its pinned indexing version, status, attempt count, and
an optional error code. A reindex uses the current profile at acceptance
and keeps the previous successful generation available until replacement
succeeds. Source content and object addresses are private.

| Status | Meaning |
| --- | --- |
| 401 | Missing or invalid credentials |
| 403 | Valid caller with insufficient permissions in the workspace |
| 404 | Unknown, foreign, or deleted resource |
| 409 | Idempotency conflict, duplicate source, active job, or concurrent profile change |
| 413 | Upload exceeds the size limit |
| 415 | Unsupported file format |
| 422 | Invalid request or an indexing profile this deployment cannot execute |
| 503 | Ingestion storage or database unavailable |

Removing a document hides it and its indexing status immediately.
The worker deletes its S3 object and removes its database rows
asynchronously. Deleting the parent knowledge base returns 409 while
documents or pending cleanup remain.

See [local ingestion](../architecture/document-ingestion.md) for the
supported local and remote profiles, deployment commands, and a complete
upload example.
