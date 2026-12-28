import { describe, expect, it } from "vitest";

import { DEFAULT_RETURN_TO, safeReturnTo } from "@/lib/return-to";

describe("safeReturnTo", () => {
  it.each(["/workspaces", "/workspaces/abc/members?after=1"])("keeps %s", (path) => {
    expect(safeReturnTo(path)).toBe(path);
  });

  it.each([
    null,
    "",
    "https://evil.test",
    "//evil.test",
    "/\\evil.test",
    "/x\\y",
    "/a\nb",
    "/auth/login",
    "workspaces",
    `/${"a".repeat(2048)}`,
  ])("replaces %j", (value) => {
    expect(safeReturnTo(value)).toBe(DEFAULT_RETURN_TO);
  });
});
