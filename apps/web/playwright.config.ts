import { defineConfig, devices } from "@playwright/test";

// Run through `make web-e2e`, which starts the API, issuer, and dashboard.
export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: process.env.KE_E2E_WEB_URL ?? "http://127.0.0.1:13000",
    // Only the loopback development issuer uses a self-signed certificate.
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
