import { describe, expect, it } from "vitest";

import { ConfigError, parseConfig } from "@/lib/config";

const valid = {
  KE_WEB_API_URL: "http://127.0.0.1:8000/",
  KE_WEB_PUBLIC_URL: "http://127.0.0.1:3000",
  KE_WEB_OIDC_ISSUER: "https://issuer.example.test",
  KE_WEB_OIDC_CLIENT_ID: "knowledge-engine-web",
  KE_WEB_SESSION_SECRET: "x".repeat(32),
};

describe("parseConfig", () => {
  it("accepts loopback HTTP and applies defaults", () => {
    const config = parseConfig(valid);
    expect(config.apiUrl).toBe("http://127.0.0.1:8000");
    expect(config.oidc.scope).toBe("openid profile email");
    expect(config.oidc.clientSecret).toBeNull();
    expect(config.oidc.audience).toBeNull();
  });

  it.each([
    ["KE_WEB_API_URL", "http://api.example.test"],
    ["KE_WEB_API_URL", "https://user:pass@api.example.test"],
    ["KE_WEB_PUBLIC_URL", "https://dashboard.example.test/app"],
    ["KE_WEB_PUBLIC_URL", "not a url"],
    ["KE_WEB_OIDC_ISSUER", "http://127.0.0.1:9443"],
    ["KE_WEB_SESSION_SECRET", "too-short"],
    ["KE_WEB_OIDC_CLIENT_ID", "  "],
  ])("rejects an unsafe %s", (name, value) => {
    expect(() => parseConfig({ ...valid, [name]: value })).toThrow(ConfigError);
  });

  it("allows HTTP to the API only on an explicit opt-in", () => {
    const internal = { ...valid, KE_WEB_API_URL: "http://api:8000" };
    expect(() => parseConfig(internal)).toThrow(ConfigError);
    expect(parseConfig({ ...internal, KE_WEB_API_ALLOW_HTTP: "true" }).apiUrl).toBe("http://api:8000");
    expect(() => parseConfig({ ...internal, KE_WEB_API_ALLOW_HTTP: "yes" })).toThrow(
      "KE_WEB_API_ALLOW_HTTP must be true or false",
    );
    // The public URL and issuer keep their own rules.
    expect(() =>
      parseConfig({ ...internal, KE_WEB_API_ALLOW_HTTP: "true", KE_WEB_PUBLIC_URL: "http://dashboard.example.test" }),
    ).toThrow(ConfigError);
  });

  it("requires every mandatory setting", () => {
    for (const name of Object.keys(valid)) {
      const env: Record<string, string> = { ...valid };
      delete env[name];
      expect(() => parseConfig(env)).toThrow(name);
    }
  });
});
