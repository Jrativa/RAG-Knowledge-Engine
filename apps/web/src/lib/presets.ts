import type { IndexingInput } from "@/lib/validate";

/**
 * The pinned local model the worker runs without any remote provider. Token
 * chunks must stay within its 254-token window.
 */
export const LOCAL_PROFILE: IndexingInput = {
  embedding_model_id: "sentence-transformers/all-MiniLM-L6-v2",
  embedding_model_revision: "c9745ed1d9f207416be6d2e6f8de32d1f16199bf",
  embedding_dimensions: 384,
  chunk_size: 128,
  chunk_overlap: 16,
  chunk_unit: "tokens",
};
