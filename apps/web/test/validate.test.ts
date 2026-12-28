import { describe, expect, it } from "vitest";

import {
  cursor,
  descriptionField,
  indexingFields,
  InvalidInput,
  MAX_UPLOAD_BYTES,
  memberRoleField,
  nameField,
  retrievalFields,
  scopesField,
  sourceFile,
  uuidField,
  versionCursor,
  workspaceTypeField,
} from "@/lib/validate";

const ID = "4f0c2a8e-7c1d-4b1e-9a51-1d2f3c4b5a69";

function form(values: Record<string, string>): FormData {
  const data = new FormData();
  for (const [key, value] of Object.entries(values)) {
    data.set(key, value);
  }
  return data;
}

describe("form validation", () => {
  it("normalizes valid values", () => {
    expect(uuidField(form({ id: ` ${ID.toUpperCase()} ` }), "id")).toBe(ID);
    expect(nameField(form({ name: "  Acme  " }))).toBe("Acme");
    expect(memberRoleField(form({ role: "editor" }))).toBe("editor");
    expect(workspaceTypeField(form({ type: "personal" }))).toBe("personal");
  });

  it.each([
    () => uuidField(form({ id: "../admin" }), "id"),
    () => uuidField(form({}), "id"),
    () => nameField(form({ name: "   " })),
    () => nameField(form({ name: "x".repeat(121) })),
    () => memberRoleField(form({ role: "owner" })),
    () => workspaceTypeField(form({ type: "team" })),
  ])("rejects invalid input %#", (check) => {
    expect(check).toThrow(InvalidInput);
  });

  it("accepts only UUID cursors", () => {
    expect(cursor(ID)).toBe(ID);
    expect(cursor("1 OR 1")).toBeUndefined();
    expect(cursor([ID])).toBeUndefined();
  });
});

describe("knowledge base inputs", () => {
  const profile = {
    embedding_model_id: " model ",
    embedding_model_revision: "rev",
    embedding_dimensions: "384",
    chunk_size: "128",
    chunk_overlap: "16",
    chunk_unit: "characters",
  };

  it("parses an indexing profile", () => {
    expect(indexingFields(form(profile))).toEqual({
      embedding_model_id: "model",
      embedding_model_revision: "rev",
      embedding_dimensions: 384,
      chunk_size: 128,
      chunk_overlap: 16,
      chunk_unit: "characters",
    });
  });

  it.each([
    ["chunk_size", "0"],
    ["chunk_size", "8193"],
    ["chunk_size", "1.5"],
    ["chunk_size", "-1"],
    ["chunk_overlap", "128"],
    ["embedding_dimensions", "65537"],
    ["embedding_model_id", ""],
    ["embedding_model_id", "x".repeat(256)],
    ["chunk_unit", "words"],
  ])("rejects %s=%s", (field, value) => {
    expect(() => indexingFields(form({ ...profile, [field]: value }))).toThrow(InvalidInput);
  });

  it("parses retrieval settings and rejects unknown choices", () => {
    const settings = { top_k: "5", ranking_mode: "reranked", strategy: "hybrid", query_rewrite: "none" };
    expect(retrievalFields(form(settings))).toEqual({
      top_k: 5,
      ranking_mode: "reranked",
      strategy: "hybrid",
      query_rewrite: "none",
    });
    expect(() => retrievalFields(form({ ...settings, top_k: "101" }))).toThrow(InvalidInput);
    expect(() => retrievalFields(form({ ...settings, strategy: "sparse" }))).toThrow(InvalidInput);
  });

  it("treats an empty description as cleared and bounds its length", () => {
    expect(descriptionField(form({ description: "  " }))).toBeNull();
    expect(descriptionField(form({ description: " notes " }))).toBe("notes");
    expect(() => descriptionField(form({ description: "x".repeat(1001) }))).toThrow(InvalidInput);
  });

  it("accepts only non-empty PDF and TXT uploads within the limit", () => {
    const upload = (file: File) => {
      const data = new FormData();
      data.set("file", file);
      return data;
    };
    expect(sourceFile(upload(new File(["hi"], "notes.TXT"))).name).toBe("notes.TXT");
    expect(() => sourceFile(upload(new File([], "empty.txt")))).toThrow(InvalidInput);
    expect(() => sourceFile(upload(new File(["x"], "run.sh")))).toThrow(InvalidInput);
    expect(() =>
      sourceFile(upload(new File([new Uint8Array(MAX_UPLOAD_BYTES + 1)], "big.pdf"))),
    ).toThrow(InvalidInput);
    expect(() => sourceFile(form({ file: "not a file" }))).toThrow(InvalidInput);
  });

  it("reads numeric cursors defensively", () => {
    expect(versionCursor("3")).toBe(3);
    expect(versionCursor("3e2")).toBeUndefined();
    expect(versionCursor("99999999999")).toBeUndefined();
    expect(versionCursor(["1"])).toBeUndefined();
  });
});

describe("service account scopes", () => {
  function scopes(values: string[]): FormData {
    const data = new FormData();
    for (const value of values) data.append("scopes", value);
    return data;
  }

  it("orders and deduplicates checked scopes", () => {
    expect(scopesField(scopes(["retrieval:query", "workspace:read", "retrieval:query"]))).toEqual([
      "workspace:read",
      "retrieval:query",
    ]);
  });

  it("allows an empty ceiling but requires a scope when asked", () => {
    expect(scopesField(scopes([]))).toEqual([]);
    expect(() => scopesField(scopes([]), "scopes", 1)).toThrow(InvalidInput);
  });

  it("rejects unknown scopes and files", () => {
    expect(() => scopesField(scopes(["workspace:admin"]))).toThrow(InvalidInput);
    const data = new FormData();
    data.append("scopes", new File(["x"], "scope.txt"));
    expect(() => scopesField(data)).toThrow(InvalidInput);
  });
});
