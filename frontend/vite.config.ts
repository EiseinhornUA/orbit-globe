import { cpSync, existsSync, readFileSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

const here = (path: string): string => fileURLToPath(new URL(path, import.meta.url));

// Cesium loads its workers, textures and widget styles at run time from
// CESIUM_BASE_URL. They are copied once into public/, which Vite serves in
// development and copies into dist/ on build.
// The copy is redone whenever the installed Cesium version differs from the
// copied one: workers from one version do not work with code from another.
const cesiumPublic = here("public/cesium");
const versionOf = (file: string): string => (existsSync(file) ? JSON.parse(readFileSync(file, "utf8")).version : "");
const installed = here("node_modules/cesium/package.json");
if (versionOf(installed) !== versionOf(`${cesiumPublic}/package.json`)) {
  rmSync(cesiumPublic, { recursive: true, force: true });
  for (const dir of ["Workers", "ThirdParty", "Assets", "Widgets"]) {
    cpSync(here(`node_modules/cesium/Build/Cesium/${dir}`), `${cesiumPublic}/${dir}`, { recursive: true });
  }
  cpSync(installed, `${cesiumPublic}/package.json`);
}

export default defineConfig({
  // satellite.js's entry point also pulls in its WebAssembly builds, which need
  // top-level await and Node modules. Only the plain SGP4 files are used here.
  resolve: { alias: { satjs: here("node_modules/satellite.js/dist") } },
  worker: { format: "es" },
  define: { CESIUM_BASE_URL: JSON.stringify("/cesium/") },
  build: { chunkSizeWarningLimit: 6000 },
  server: { proxy: { "/api": "http://localhost:8000", "/tiles": "http://localhost:8000" } },
  test: { include: ["src/**/*.test.ts"] },
});
