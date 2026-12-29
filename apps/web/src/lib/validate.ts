/** Input checks for Server Actions. FormData is untrusted: never skip these. */

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const MEMBER_ROLES = ["admin", "editor", "viewer"] as const;
export const WORKSPACE_TYPES = ["organization", "personal"] as const;
export type MemberRole = (typeof MEMBER_ROLES)[number];
export type WorkspaceType = (typeof WORKSPACE_TYPES)[number];

export class InvalidInput extends Error {}

function text(form: FormData, field: string): string {
  const value = form.get(field);
  if (typeof value !== "string") {
    throw new InvalidInput(`Missing ${field}`);
  }
  return value.trim();
}

export function uuidField(form: FormData, field: string): string {
  const value = text(form, field);
  if (!UUID.test(value)) {
    throw new InvalidInput("Enter a valid ID");
  }
  return value.toLowerCase();
}

export function nameField(form: FormData, field = "name"): string {
  const value = text(form, field);
  if (value.length < 1 || value.length > 120) {
    throw new InvalidInput("Enter a name of 1 to 120 characters");
  }
  return value;
}

function oneOf<T extends string>(
  form: FormData,
  field: string,
  allowed: readonly T[],
): T {
  const value = text(form, field);
  if (!(allowed as readonly string[]).includes(value)) {
    throw new InvalidInput(`Choose a valid ${field}`);
  }
  return value as T;
}

export function memberRoleField(form: FormData, field = "role"): MemberRole {
  return oneOf(form, field, MEMBER_ROLES);
}

export function workspaceTypeField(form: FormData, field = "type"): WorkspaceType {
  return oneOf(form, field, WORKSPACE_TYPES);
}

/** A keyset pagination cursor from the query string, or undefined. */
export function cursor(value: string | string[] | undefined): string | undefined {
  return typeof value === "string" && UUID.test(value) ? value : undefined;
}

export const RANKING_MODES = ["dense", "reranked"] as const;
export const STRATEGIES = ["dense", "lexical", "hybrid"] as const;
export const QUERY_REWRITES = ["none", "ollama"] as const;
export const CHUNK_UNITS = ["tokens", "characters"] as const;
/** A numeric keyset cursor, such as an indexing profile version, or undefined. */
export function versionCursor(value: string | string[] | undefined): number | undefined {
  return typeof value === "string" && /^\d{1,10}$/.test(value) && Number(value) <= 2147483647
    ? Number(value)
    : undefined;
}

/** The API's upload limit. */
export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;

export function integerField(
  form: FormData,
  field: string,
  min: number,
  max: number,
): number {
  const value = text(form, field);
  if (!/^\d+$/.test(value)) {
    throw new InvalidInput(`Enter a whole number for ${field.replaceAll("_", " ")}`);
  }
  const number = Number(value);
  if (number < min || number > max) {
    throw new InvalidInput(`${field.replaceAll("_", " ")} must be ${min} to ${max}`);
  }
  return number;
}

/** Optional free text. An empty value becomes null, which clears the field. */
export function descriptionField(form: FormData, field = "description"): string | null {
  const value = text(form, field);
  if (value.length > 1000) {
    throw new InvalidInput("Enter a description of at most 1000 characters");
  }
  return value || null;
}

export function identifierField(form: FormData, field: string): string {
  const value = text(form, field);
  if (value.length < 1 || value.length > 255) {
    throw new InvalidInput(`Enter a ${field.replaceAll("_", " ")} of 1 to 255 characters`);
  }
  return value;
}

export function choiceField<T extends string>(
  form: FormData,
  field: string,
  allowed: readonly T[],
): T {
  return oneOf(form, field, allowed);
}

export type IndexingInput = {
  embedding_model_id: string;
  embedding_model_revision: string;
  embedding_dimensions: number;
  chunk_size: number;
  chunk_overlap: number;
  chunk_unit: (typeof CHUNK_UNITS)[number];
};

export function indexingFields(form: FormData): IndexingInput {
  const chunkSize = integerField(form, "chunk_size", 1, 8192);
  const chunkOverlap = integerField(form, "chunk_overlap", 0, 8191);
  if (chunkOverlap >= chunkSize) {
    throw new InvalidInput("chunk overlap must be smaller than chunk size");
  }
  return {
    embedding_model_id: identifierField(form, "embedding_model_id"),
    embedding_model_revision: identifierField(form, "embedding_model_revision"),
    embedding_dimensions: integerField(form, "embedding_dimensions", 1, 65536),
    chunk_size: chunkSize,
    chunk_overlap: chunkOverlap,
    chunk_unit: oneOf(form, "chunk_unit", CHUNK_UNITS),
  };
}

export type RetrievalInput = {
  top_k: number;
  ranking_mode: (typeof RANKING_MODES)[number];
  strategy: (typeof STRATEGIES)[number];
  query_rewrite: (typeof QUERY_REWRITES)[number];
};

export function retrievalFields(form: FormData): RetrievalInput {
  return {
    top_k: integerField(form, "top_k", 1, 100),
    ranking_mode: oneOf(form, "ranking_mode", RANKING_MODES),
    strategy: oneOf(form, "strategy", STRATEGIES),
    query_rewrite: oneOf(form, "query_rewrite", QUERY_REWRITES),
  };
}

/** A non-empty .txt or .pdf upload within the API's size limit. */
export function sourceFile(form: FormData, field = "file"): File {
  const file = form.get(field);
  if (!(file instanceof File) || file.size === 0) {
    throw new InvalidInput("Choose a non-empty file");
  }
  if (!/\.(txt|pdf)$/i.test(file.name)) {
    throw new InvalidInput("Only .txt and .pdf files are supported");
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    throw new InvalidInput("The file exceeds the 10 MiB limit");
  }
  return file;
}

/** An Idempotency-Key the page generated, so a resubmitted form is not duplicated. */
export function idempotencyKey(form: FormData): string {
  return uuidField(form, "idempotency_key");
}

export const SERVICE_SCOPES = [
  "workspace:read",
  "members:read",
  "knowledge_bases:read",
  "knowledge_bases:write",
  "retrieval:query",
  "documents:read",
  "documents:write",
  "evaluations:read",
  "evaluations:write",
] as const;
export type ServiceScope = (typeof SERVICE_SCOPES)[number];
export const SERVICE_ACCOUNT_STATUSES = ["active", "suspended"] as const;

/** Checked scope boxes, deduplicated and in a stable order. */
export function scopesField(form: FormData, field = "scopes", minimum = 0): ServiceScope[] {
  const values = form.getAll(field);
  if (values.some((value) => typeof value !== "string" || !(SERVICE_SCOPES as readonly string[]).includes(value))) {
    throw new InvalidInput("Choose only supported scopes");
  }
  const chosen = SERVICE_SCOPES.filter((scope) => values.includes(scope));
  if (chosen.length < minimum) {
    throw new InvalidInput("Choose at least one scope");
  }
  return chosen;
}
