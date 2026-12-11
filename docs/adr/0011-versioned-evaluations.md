# 0011. Evaluate versioned published corpora

Status: Accepted

Evaluation datasets, versions and reports belong to one workspace and
knowledge base. Compound foreign keys enforce this scope. Forced RLS and
existing human knowledge-base permissions govern read and insert access.
The runtime has no update or delete grant on evaluation history. Knowledge-base
deletion cascades through evaluation history. Document deletion proceeds
independently because reports retain corpus identifiers as historical data.

Each version records cases, document relevance grades and the current
successful generation and indexing version for every corpus document.
Publishing uses the workspace write authorization lock and an expected
version, so concurrent writers cannot overwrite one another. The runner
checks current membership, corpus generations and active indexing profile
during execution and locks the relevant rows during the final report write.
Provider calls occur outside transactions.

Small synchronous comparisons run through the existing search and generation
services. One run per API process may execute at a time. The overall
deadline is 120 seconds. An in-flight provider operation can retain the
process slot until it returns. A deadline or corpus change discards the
unfinished report. Deployment proxy timeouts should account for synchronous
execution. Multi-process deployments have one slot per API process.

The long-context baseline uses a separate narrowly granted database reader
for the same published chunks in stable document and ordinal order. An
overflow sentinel lets the runner reject corpora beyond the common prompt
evidence limit. No raw chunk, prompt or generated answer is saved in a report.

Reproducibility requires access to the pinned corpus and compatible models.
The report records the schema and algorithm version, dataset and configuration
digests, active indexing configuration, corpus generation IDs, and model
identities. Configured Ollama tags have unknown immutable revisions.

Retrieval uses document judgments and chunk rank positions. A repeated document
can only receive relevance credit once and still consumes each returned chunk's
position. Precision divides by requested K, recall divides by the number of
positively judged documents, and nDCG uses graded relevance gains.
Generation uses normalized exact match and multiset token F1 against a
reference, source citation overlap and labeled abstention accuracy. These are
deterministic proxies for specific behavior. To assess semantic correctness
or faithfulness, review the generated answers and evidence independently.

Operation data uses a monotonic clock. Retrieval time includes query rewriting.
Ollama usage comes from its HTTP response envelope and is distinct for
generation and rewriting. If any expected usage entry is unavailable, the
stage total and its cost are null. USD estimates additionally require both
explicit per-stage input/output rates per million tokens and a pricing revision.
These rates exclude hardware, electricity and infrastructure costs.
