import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";

import { contentSecurityPolicy, proxy } from "@/proxy";

describe("proxy", () => {
  it("sends a per-request nonce policy without unsafe-inline", () => {
    const first = proxy(new NextRequest("http://127.0.0.1:3000/workspaces"));
    const second = proxy(new NextRequest("http://127.0.0.1:3000/workspaces"));
    const policy = first.headers.get("content-security-policy") ?? "";
    expect(policy).toMatch(/script-src 'self' 'nonce-[A-Za-z0-9+/=]+' 'strict-dynamic'/);
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).not.toContain("unsafe-inline");
    expect(policy).not.toBe(second.headers.get("content-security-policy"));
    expect(first.headers.get("cache-control")).toBe("private, no-store");
  });

  it("allows eval only in development", () => {
    expect(contentSecurityPolicy("n", true)).toContain("'unsafe-eval'");
    expect(contentSecurityPolicy("n", false)).not.toContain("unsafe-eval");
  });

  it("overwrites a client-supplied return path", () => {
    const request = new NextRequest("http://127.0.0.1:3000/workspaces?after=x", {
      headers: { "x-ke-path": "https://evil.test" },
    });
    const response = proxy(request);
    expect(response.headers.get("x-middleware-request-x-ke-path")).toBe(
      "/workspaces?after=x",
    );
  });
});
