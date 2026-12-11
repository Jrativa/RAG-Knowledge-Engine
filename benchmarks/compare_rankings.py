"""Compare dense and reranked results on a fixed synthetic smoke dataset."""

import json
from math import ceil, fsum
from statistics import median
from time import perf_counter

from knowledge_engine.retrieval.providers import (
    CROSS_ENCODER_ID,
    CROSS_ENCODER_REVISION,
    DENSE_IDENTITY,
    LocalCrossEncoder,
    LocalQueryEncoder,
)
from knowledge_engine.retrieval.service import MINIMUM_DENSE_SCORE
from knowledge_engine.workers.ingestion import load_sentence_transformer

PASSAGES = {
    "reset_password": (
        "Choose Forgot password on the sign-in page to email a reset link."
    ),
    "reset_mfa": (
        "An administrator can reset multifactor authentication in member settings."
    ),
    "recovery_codes": (
        "Recovery codes let you sign in if your security key is unavailable."
    ),
    "rotate_key": (
        "Create a second API key, update the integration, and revoke the old key."
    ),
    "replace_certificate": (
        "Generate a new TLS certificate and reload the reverse proxy."
    ),
    "service_key_ttl": (
        "Service API keys expire after 30 days unless you set a shorter term."
    ),
    "cancel_subscription": "Open the billing portal and select Cancel subscription.",
    "prorated_credit": (
        "Changing plans mid-cycle applies a prorated credit to your next bill."
    ),
    "delete_files": (
        "Deleted documents disappear from search before storage cleanup finishes."
    ),
    "pending_upload": (
        "An upload is queued while the worker parses and indexes the source."
    ),
    "change_slug": (
        "Rename a workspace in Settings. Existing workspace links remain valid."
    ),
    "account_delete": "Contact account support to request deletion of your profile.",
}
LABELS = (
    ("What if I forgot my login password?", {"reset_password"}),
    ("I lost my authenticator or hardware key. How can I sign in?", {"recovery_codes"}),
    ("How do we roll API credentials without downtime?", {"rotate_key"}),
    ("When does a service credential become invalid by default?", {"service_key_ttl"}),
    ("How do I stop a recurring plan payment?", {"cancel_subscription"}),
    ("What happens to search results when a document is removed?", {"delete_files"}),
)
TOP_K = 3


def main() -> None:
    dense, reranker = LocalQueryEncoder(), LocalCrossEncoder()
    indexed = dict(
        zip(
            PASSAGES,
            load_sentence_transformer().embed(list(PASSAGES.values())),
            strict=True,
        )
    )
    dense.encode(LABELS[0][0])
    reranker.score(LABELS[0][0], list(PASSAGES.values()))
    results: dict[str, list[tuple[float, float, float]]] = {"dense": [], "reranked": []}
    rankings = []
    for query, relevant in LABELS:
        started = perf_counter()
        vector = dense.encode(query)
        candidates = sorted(
            indexed,
            key=lambda key: (
                -fsum(a * b for a, b in zip(vector, indexed[key], strict=True)),
                key,
            ),
        )
        candidates = [
            key
            for key in candidates
            if fsum(a * b for a, b in zip(vector, indexed[key], strict=True))
            >= MINIMUM_DENSE_SCORE
        ][: min(100, 4 * TOP_K)]
        dense_time = (perf_counter() - started) * 1000
        rank_started = perf_counter()
        scores = (
            reranker.score(query, [PASSAGES[key] for key in candidates])
            if candidates
            else []
        )
        reranked = [
            key
            for _, key in sorted(
                zip(scores, candidates, strict=True),
                key=lambda item: item[0],
                reverse=True,
            )
        ]
        reranked_time = (perf_counter() - rank_started) * 1000 + dense_time
        rankings.append(
            {
                "query": query,
                "relevant": sorted(relevant),
                "dense": candidates[:TOP_K],
                "reranked": reranked[:TOP_K],
            }
        )
        for mode, order, milliseconds in (
            ("dense", candidates[:TOP_K], dense_time),
            ("reranked", reranked[:TOP_K], reranked_time),
        ):
            recall = len(relevant.intersection(order)) / len(relevant)
            reciprocal = next(
                (1 / rank for rank, key in enumerate(order, 1) if key in relevant), 0.0
            )
            results[mode].append((recall, reciprocal, milliseconds))

    summaries = {}
    for mode, outcomes in results.items():
        times = sorted(item[2] for item in outcomes)
        summaries[mode] = {
            "recall@3": fsum(item[0] for item in outcomes) / len(outcomes),
            "mrr@3": fsum(item[1] for item in outcomes) / len(outcomes),
            "p50_ms": median(times),
            "p95_ms": times[ceil(0.95 * len(times)) - 1],
        }
    print(
        json.dumps(
            {
                "dataset": "synthetic account help v1",
                "query_count": len(LABELS),
                "top_k": TOP_K,
                "embedding_model": DENSE_IDENTITY.id,
                "embedding_revision": DENSE_IDENTITY.revision,
                "reranker_model": CROSS_ENCODER_ID,
                "reranker_revision": CROSS_ENCODER_REVISION,
                "metrics": summaries,
                "rankings": rankings,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
