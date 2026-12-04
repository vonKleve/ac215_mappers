// End-to-end tests of the MAP stack through its real frontend.
//
// How to run (from the repo root):
//   docker compose -f compose.yaml -f compose.ci.yaml up -d --build --wait   # app answers with the stub model
//   cd e2e && npm ci && npx playwright install --with-deps chromium && npx playwright test
//
// Environment variables (defaults match the Compose ports):
//   MAP_E2E_BASE_URL  the frontend      default http://localhost:8501
//   MAP_E2E_API_URL   app, directly     default http://localhost:8000/api/v1  (uploads: nginx does not forward them)
import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./tests",
  // One browser at a time: the stack is shared, and nginx limits sign-ups and logins per IP
  workers: 1,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.MAP_E2E_BASE_URL ?? "http://localhost:8501",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
