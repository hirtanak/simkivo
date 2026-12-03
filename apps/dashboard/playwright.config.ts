// End-to-end tests of the dashboard against an in-browser mock of the API (e2e/mock-api.ts).
// `npm run e2e` builds nothing: run `npm run build` first. Locally without Playwright's own
// browser, use the installed Chrome: PW_CHANNEL=chrome npm run e2e
import { defineConfig, devices } from "@playwright/test";

const PORT = 3100;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "off",
    ...devices["Desktop Chrome"],
    channel: process.env.PW_CHANNEL || undefined,
  },
  webServer: {
    // loopback only, plain HTTP: the production entry point (server.mjs) adds TLS and login
    command: `npx next start -H 127.0.0.1 -p ${PORT}`,
    url: `http://127.0.0.1:${PORT}/login`,
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
});
