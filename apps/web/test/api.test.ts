import { beforeEach, describe, expect, it, vi } from "vitest";

const redirect = vi.fn((url: string) => {
  throw new Error(`redirect:${url}`);
});
const notFound = vi.fn(() => {
  throw new Error("not-found");
});

vi.mock("next/navigation", () => ({ redirect, notFound }));
vi.mock("next/headers", () => ({
  headers: async () => new Headers({ "x-ke-path": "/workspaces/a?b=1" }),
}));

const { ApiError, detailOf, expectOk, formError } = await import("@/lib/api");

function result(status: number, error?: unknown, data?: unknown) {
  return { response: new Response(null, { status }), error, data };
}

describe("API result handling", () => {
  beforeEach(() => {
    redirect.mockClear();
  });

  it("returns data on success", async () => {
    expect(await expectOk(result(200, undefined, { id: "w" }))).toEqual({ id: "w" });
  });

  it("sends 401 to sign-in with the current path", async () => {
    await expect(expectOk(result(401))).rejects.toThrow(
      "redirect:/signin?returnTo=%2Fworkspaces%2Fa%3Fb%3D1",
    );
    await expect(formError(result(401))).rejects.toThrow("redirect:");
  });

  it("maps 404 to not-found and other failures to ApiError", async () => {
    await expect(expectOk(result(404))).rejects.toThrow("not-found");
    await expect(expectOk(result(503, { detail: "Down" }))).rejects.toBeInstanceOf(ApiError);
  });

  it("explains failed mutations without echoing validation internals", async () => {
    expect(await formError(result(403))).toEqual({
      error: "You do not have permission to do that in this workspace.",
    });
    expect(await formError(result(409, { detail: "Member already exists" }))).toEqual({
      error: "Member already exists",
    });
    expect(await formError(result(422, { detail: [{ loc: ["body"], msg: "bad" }] }))).toEqual({
      error: "Check the values and try again.",
    });
    expect(await formError(result(429, { detail: "Rate limit exceeded" }))).toEqual({
      error: "Too many requests. Wait a minute and try again.",
    });
    expect(await formError(result(500))).toEqual({ error: "Something went wrong. Try again." });
  });

  it("reads string details only", () => {
    expect(detailOf({ detail: "Nope" })).toBe("Nope");
    expect(detailOf("text")).toBe("Unexpected response");
  });
});
