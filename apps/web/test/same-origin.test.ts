import { describe, expect, it } from "vitest";

import { isSameOrigin } from "@/lib/same-origin";

const origin = "https://dashboard.example.test";

describe("isSameOrigin", () => {
  it("trusts Sec-Fetch-Site when the browser sends it", () => {
    expect(isSameOrigin(new Headers({ "sec-fetch-site": "same-origin" }), origin)).toBe(true);
    expect(
      isSameOrigin(new Headers({ "sec-fetch-site": "cross-site", origin }), origin),
    ).toBe(false);
  });

  it("falls back to an exact Origin match", () => {
    expect(isSameOrigin(new Headers({ origin }), origin)).toBe(true);
    expect(isSameOrigin(new Headers({ origin: "https://evil.test" }), origin)).toBe(false);
    expect(isSameOrigin(new Headers(), origin)).toBe(false);
  });
});
