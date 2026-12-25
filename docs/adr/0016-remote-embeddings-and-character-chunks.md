# 0016. Remote embeddings with character chunking

Status: Accepted

Indexing only ran the pinned local Sentence Transformers model, and
profiles measured chunks in that model's tokens. AGENTS.md requires
replaceable embedding providers. Integrators who run Knowledge Engine as a
microservice often already operate an embedding endpoint. A remote endpoint
exposes no tokenizer, so token chunking cannot run against it.
[ADR 0015](0015-openai-compatible-generation.md) left this open.

Indexing profiles gain `chunk_unit`, either `tokens` or `characters`.
Migration 0015 defaults existing profiles to `tokens`, so their chunks and
behavior are unchanged. The local model accepts either unit.

Character chunking is a recursive, boundary-aware splitter that does not
depend on any model. It splits at the coarsest boundary that keeps a piece
within `chunk_size` characters: paragraphs, then lines, then sentences, then
words. Unbroken text gets a hard cut. Pieces are packed greedily, and each
new chunk repeats up to `chunk_overlap` characters of whole trailing pieces
from the previous one. The same input always yields the same chunks.

A remote model is configured once per deployment with
`KE_EMBEDDING_PROVIDER` set to `ollama` (`/api/embed`) or
`openai_compatible` (`/embeddings`). The operator also supplies the model
name, a revision label, dimensions, and `max_input_tokens`. An upload or
reindex is accepted only when the current profile matches one available
model's ID, revision, and dimensions exactly. A remote profile must also
use `chunk_unit=characters` with `chunk_size` no larger than
`max_input_tokens`. One character produces at most about one token in
common tokenizers, so this bound keeps chunks inside the window without a
tokenizer. Queries are encoded by the model whose identity matches the
active profile, so indexing and query vectors always come from the same
model.

Nothing is truncated silently. Ollama receives `truncate: false`. If the
endpoint rejects an input with 400, 413, or 422, the job fails as
`invalid_source`, and a query returns the existing token-window error.
Other failures, as well as responses with the wrong count, order, or
dimension, raise `model_unavailable`, which the worker retries. Responses
are read with the bounded HTTP client from ADR 0015. The limit scales with
the batch size and dimensions. API keys follow the same HTTPS-or-loopback
rule.

Consequences: a hosted endpoint has no immutable revision, so the
revision is an unverifiable operator label. Operators must change it when
the provider's model may have changed, then publish a new profile and
reindex. Dimensions are checked on every response instead of with a probe
when a profile is published, because publishing stays a database-only
operation. Character chunks use the token window less fully than token
chunks. Only one remote model can be configured at a time. The API and the
worker must share the same embedding settings. The worker image still
installs Torch, even for remote-only deployments.
