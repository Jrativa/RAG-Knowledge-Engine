import { afterEach, describe, expect, it, vi } from "vitest";

import { seal, unseal } from "@/lib/seal";

const secret = "s".repeat(32);

describe("sealed values", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("round-trips without exposing the payload", async () => {
    const value = await seal({ accessToken: "token-value" }, "session", 60, secret);
    expect(value).not.toContain("token-value");
    expect(Buffer.from(value.split(".")[0] ?? "", "base64url").toString()).toContain("A256GCM");
    expect((await unseal(value, "session", secret))?.accessToken).toBe("token-value");
  });

  it("refuses another purpose, secret, or a tampered value", async () => {
    const value = await seal({ state: "a" }, "login", 60, secret);
    expect(await unseal(value, "session", secret)).toBeNull();
    expect(await unseal(value, "login", "t".repeat(32))).toBeNull();
    const parts = value.split(".");
    parts[3] = (parts[3]?.startsWith("A") ? "B" : "A") + (parts[3] ?? "").slice(1);
    expect(await unseal(parts.join("."), "login", secret)).toBeNull();
    expect(await unseal("garbage", "login", secret)).toBeNull();
  });

  it("expires", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    const value = await seal({ state: "a" }, "login", 60, secret);
    vi.setSystemTime(new Date("2026-01-01T00:01:01Z"));
    expect(await unseal(value, "login", secret)).toBeNull();
  });
});
