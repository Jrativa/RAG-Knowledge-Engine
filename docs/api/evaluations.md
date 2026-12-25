# Evaluation API

Evaluation routes are scoped to a workspace and knowledge base. A human
workspace member with knowledge-base read permission may list, inspect and
export records. Dataset creation, version publication and evaluation runs
require knowledge-base update permission. A service key for the same
workspace can read with `knowledge_bases:read` and `evaluations:read`.
Writes and runs also require `retrieval:query` and `evaluations:write`.

All paths below start with `/v1/workspaces/{workspace_id}/knowledge-bases/{kb_id}`.

| Method | Path | Behavior |
| --- | --- | --- |
| POST | `/evaluation-datasets` | Create a dataset and immutable version 1. |
| GET | `/evaluation-datasets` | List dataset IDs, names and latest versions. |
| POST | `/evaluation-datasets/{dataset_id}/versions` | Publish a version using `expected_version`. |
| GET | `/evaluation-datasets/{dataset_id}/versions/{version}` | Read one version and its digest. |
| POST | `/evaluations` | Run and persist a comparison synchronously. |
| GET | `/evaluations` | List report metadata. |
| GET | `/evaluations/{report_id}` | Read a stored report. |
| GET | `/evaluations/{report_id}/export` | Download the same JSON as an attachment. |

List endpoints support `after` with the last returned UUID and `limit` with
a default of 50. A missing or inaccessible resource returns 404. A member
with read permission who tries to write receives 403. A stale version write
or changed corpus during execution returns 409. An oversized comparison or
long-context input returns 422. A busy runner or expired execution deadline
returns 503. Per-case provider failure uses a redacted error code and
excludes the failed stage from metric means.

## Compare dense and hybrid retrieval locally

The [evaluation architecture](../architecture/evaluation.md) explains the metrics,
retention, and operational settings.

Start the [retrieval stack](../architecture/retrieval.md). Set
`WORKSPACE_ID`, `KB_ID`, and `ACCESS_TOKEN`, then set `RELEVANT_DOC` and
`DISTRACTOR_DOC` to two published document IDs in the knowledge base.
Use sample documents where the first answers the question about key rotation
and the second supplies an unrelated passage. Use a compatible indexing
profile and an enabled query encoder.

```bash
base="http://127.0.0.1:8000/v1/workspaces/$WORKSPACE_ID/knowledge-bases/$KB_ID"
request() {
  curl --config <(printf 'header = "Authorization: Bearer %s"\n' "$ACCESS_TOKEN") \
    --fail-with-body --silent --show-error "$@"
}

dataset="$(jq -n --arg relevant "$RELEVANT_DOC" --arg distractor "$DISTRACTOR_DOC" '
  {
    name: "Credential help",
    document_ids: [$relevant, $distractor],
    cases: [{
      id: "rotation",
      query: "How do I rotate an API key?",
      relevance: {($relevant): 3},
      reference_answer: "Create a new key and revoke the old key.",
      expected_abstention: false
    }]
  }' | request -H 'Content-Type: application/json' --data-binary @- \
  "$base/evaluation-datasets")"
dataset_id="$(jq -er '.dataset_id' <<< "$dataset")"
version="$(jq -er '.version' <<< "$dataset")"

run="$(jq -n --arg id "$dataset_id" --argjson version "$version" '
  {
    dataset_id: $id,
    dataset_version: $version,
    configurations: [
      {name: "dense", kind: "retrieval", strategy: "dense", top_k: 3},
      {name: "hybrid", kind: "retrieval", strategy: "hybrid", top_k: 3}
    ]
  }' | request -H 'Content-Type: application/json' --data-binary @- \
  "$base/evaluations")"
run_id="$(jq -er '.id' <<< "$run")"
request "$base/evaluations/$run_id" | jq '.report.experiments'
request "$base/evaluations/$run_id/export" -o "evaluation-$run_id.json"
```

A version contains 1–100 unique published documents and 1–12 uniquely
named cases. Relevance uses grades 0–3, keyed by corpus document UUID.
Reference answers and expected abstention are optional. Publish another
version by sending a new `document_ids` and `cases` alongside the previous
`expected_version`.

A comparison takes 1–4 named configurations, with at most 16 total case
executions. Use `kind: "generation"` to run the same retrieval
configuration and score generation, or `kind: "long_context"` with just a
name to send the entire corpus through the same generator without retrieval.
Long context requires at most eight published chunks and 12,000 characters
in total. Reports save ranks, citation identifiers, metrics and usage.
Dataset questions and labels are accessible through the version API.
