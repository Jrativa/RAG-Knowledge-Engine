# API versioning and the OpenAPI contract

The HTTP API is versioned by path. Every application route begins with
`/v1`, except the unversioned `/health/live` and `/health/ready` probes.
[`openapi.json`](openapi.json) is the committed contract for `/v1`. It is
generated from the application and reviewed in pull requests like code.

## Compatibility policy for /v1

Within `/v1`, changes are additive. A client written against an earlier
contract keeps working when the server:

- adds an operation, an optional request field, or an optional query
  parameter;
- adds a response field, which clients must ignore if unknown;
- adds a value to a response enum, which clients must handle gracefully;
- relaxes a validation limit.

These changes are breaking and need a new `/v2` path, served alongside
`/v1` for at least one minor release with a deprecation notice:

- removing or renaming an operation, field, parameter, or enum value;
- making an optional request field required, or adding a required one;
- changing a field's type or meaning, an operation ID, or a success status;
- tightening a validation limit or a required authorization scope.

Security fixes may tighten authorization within `/v1`. Their release notes
must say so.

`info.version` in the contract is the server package version. It changes
with each release and does not identify the API version.

## Operation IDs

Each operation has a stable, snake_case `operationId`, such as `retrieve` or
`upload_document`. Generated SDKs and the
[Python client](../../clients/python/README.md) name their methods after
them. The IDs are listed in `apps/backend/src/knowledge_engine/core/openapi.py`.
A route without an entry there fails at application startup.

## Changing the contract

After changing a route or a request or response model, regenerate the
contract and review the diff against the policy above.

```sh
make openapi
git diff docs/api/openapi.json
```

`make check` fails while the committed contract differs from the
application. The Python client's tests check its routes, request fields,
and response shapes against the same file.

The dashboard generates its TypeScript types from the same file with
`npm run generate:api` in `apps/web`, and `npm run check:api` fails when
they are stale.

To generate a client in another language, point an OpenAPI 3.1 generator
at `docs/api/openapi.json`, or at `/openapi.json` on a running server of the
same version.
