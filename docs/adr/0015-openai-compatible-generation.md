# 0015. Support OpenAI-compatible servers for generation and rewriting

Status: Accepted

Generation and query rewriting only supported Ollama. AGENTS.md requires
replaceable providers that do not depend on one product. Many self-hosted
servers (vLLM, LM Studio, llama.cpp, LocalAI) and hosted APIs implement the
OpenAI chat completions API. One adapter for that API therefore covers most
deployments without a vendor SDK.

Add `KE_GENERATION_PROVIDER` and `KE_REWRITE_PROVIDER`, each `ollama` (the
default, so existing deployments are unchanged) or `openai_compatible`. The
new adapter posts to `{base_url}/chat/completions` with temperature 0, a
token limit, and a JSON schema response format. The adapter uses the same
prompt, evidence bound, and system instruction as Ollama, which now live in a
shared, provider-neutral module. Both adapters share one bounded HTTP reader:
30-second deadline, 64 KiB response limit, and no proxy environment.

The application still validates each answer and citation, so schema support
on the server only improves the success rate. A completion whose
`finish_reason` is not `stop` is treated as unavailable rather than parsed.
Token usage comes from `usage.prompt_tokens` and `usage.completion_tokens`
and feeds the existing evaluation cost estimates.

API keys are `SecretStr` values read from the environment. They are sent
only as a Bearer header and are refused at startup for plain-HTTP URLs
unless the host is loopback.

Consequences: a hosted provider receives questions and bounded evidence, so
operators must accept its data handling. Servers that reject `json_schema`
responses do not work yet. The knowledge base value `query_rewrite=ollama`
now means "the configured rewriter", and a provider-neutral name is left for
a later migration. Embeddings still use the pinned local Sentence
Transformers model, because chunking depends on its tokenizer. Remote
embedding providers are covered by
[ADR 0016](0016-remote-embeddings-and-character-chunks.md).
