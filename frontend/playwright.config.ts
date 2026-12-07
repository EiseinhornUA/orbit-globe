import { readFileSync } from "node:fs";
import { defineConfig } from "@playwright/test";

// ORBIT_URL picks the target (default: the local server from `python -m backend.local`).
// ORBIT_AUTH_FILE points at a "user:password" file for a password-protected deployment.
const authFile = process.env.ORBIT_AUTH_FILE;
const credentials = authFile ? readFileSync(authFile, "utf8").trim() : "";
const separator = credentials.indexOf(":");   // the password itself may contain colons
const [username, password] = [credentials.slice(0, separator), credentials.slice(separator + 1)];

export default defineConfig({
  testDir: "e2e",
  testMatch: "*.spec.ts",
  timeout: 120_000,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: process.env.ORBIT_URL ?? "http://127.0.0.1:8000",
    viewport: { width: 1440, height: 900 },
    httpCredentials: username ? { username, password } : undefined,
    // WebGL needs a real graphics backend in headless Chromium.
    launchOptions: { args: ["--use-angle=metal", "--ignore-gpu-blocklist", "--enable-webgl"] },
  },
});
