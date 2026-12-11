# 0008. Store document sources separately and publish fenced generations

Status: Accepted

Store original sources in one private S3-compatible bucket. PostgreSQL
retains workspace and knowledge-base ownership, source metadata,
indexing jobs, the outbox, chunks, and embeddings. Object paths are
derived from internal UUIDs and carry no user-supplied names.

An authenticated upload commits a staging reservation before writing
the source object. The API locks the reservation during the bounded S3
write and then queues the job and outbox together. If the process dies
before queueing, a matching retry can resume the reservation. The
dispatcher schedules abandoned reservations for cleanup after 30 minutes.

PostgreSQL is the source of truth for job state. The outbox republishes
jobs after an unacknowledged dispatch or expired lease. Redis carries job
UUIDs through Celery. Job claims advance a lease token, and a worker must
present the current token before that lease expires to complete the job.
The database publishes all chunks and switches the generation pointer
atomically. A cancelled or superseded job cannot republish a generation.
A failed reindex preserves the last successful generation.

An API delete first tombstones the row and cancels any open indexing job.
A separate durable job then deletes the source and removes dependent rows.
The worker retries deletion if storage is unavailable. PostgreSQL prevents
deletion of a knowledge base until its sources have been cleaned up.
Downgrading to 0007 also requires completing deletion for every source.

The schema forces row-level security on document, job, chunk, and outbox
tables. API metadata reads require current human workspace membership.
Scoped API functions acquire the existing workspace authorization lock.
The separate worker role has no table privileges and can execute only the
four queue and processing functions. Those functions operate through exact
job or outbox claim IDs and database-recorded tenant bindings. Foreign keys
align documents, job generations, profile versions, and embedding dimensions.

Phase 3 implements a CPU Sentence Transformers adapter for one pinned
all-MiniLM-L6-v2 revision. Automated tests inject deterministic embeddings.
The worker performs PDF/TXT extraction, token chunking, and embedding as
separate stages and disables remote model code. Cap input bytes, pages,
extracted text, and chunks to bound processing. Retrieval strategies and
vector search indexes belong to later phases.
