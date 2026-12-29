# ADR 0021: Queued evaluation runs executed as the requester

## Status

Accepted

## Context

`POST /evaluations` runs inside the API process, one at a time, for at most
120 seconds and 16 case executions. That keeps a request bounded but makes
realistic datasets impossible to evaluate and holds an API worker while
models run. The contract treats a changed success status as breaking, so
the synchronous operation cannot simply become asynchronous.

Every read and write in an evaluation is authorized by PostgreSQL through
the actor context that the runtime role sets per transaction: the user, or
the service account and key. Membership, roles, scopes, expiry, and
revocation are checked on every transaction, not once per request.

## Decision

Add `POST /evaluation-runs`, which validates the request, checks access and
size, and inserts a queued run, plus read and list operations. The
synchronous operation stays unchanged.

A run records who asked: `requested_by`, or `service_account_id` and
`service_key_id`. The insert policy requires these columns to equal the
transaction's actor context, so a run cannot be queued on someone else's
behalf. The runtime role can select and insert runs but never update or
delete them.

A separate Celery worker, on the `evaluations` queue, uses the runtime
database role and runs the evaluation with the stored requester as its
actor. The existing runner and repository therefore apply the same checks
as the API, again in every transaction. Removing a member or revoking a key
stops the run with `access_revoked`.

Queue state changes through `SECURITY DEFINER` functions:

- `evaluation_run_dispatch` and `_ack` publish due runs, like the ingestion
  outbox, so a lost message is published again after a minute.
- `evaluation_run_claim` takes a 15 minute lease and counts the attempt.
- `evaluation_run_finish` applies only for the holder of an unexpired
  lease. A success is recorded in the same transaction that inserts the
  report, so a worker that lost its lease discards its report.
- Transient failures are retried up to three attempts with a growing
  backoff. Invalid requests, changed corpora, revoked access, and the time
  limit fail at once.

Queued runs allow 200 case executions and 10 minutes. Datasets may hold 50
cases, up from 12; versions above 16 executions can only run queued. A
workspace may have five queued or running runs.

## Consequences

- The evaluation worker holds the runtime credential and can act as any
  requester. That is no more than the API can already do, but it is one
  more process to protect. A dedicated role would need a separate policy
  set for every evaluated table.
- The dispatch functions return run IDs across workspaces to the runtime
  role. IDs reveal nothing else, and claiming one only runs it as its own
  requester.
- A service key that expires during a run fails it. Integrations should
  queue runs with keys that outlive them.
- Runs cannot be cancelled yet. Without the evaluation worker, runs stay
  queued.
- A repeated POST queues another run; the active run limit bounds the cost.
