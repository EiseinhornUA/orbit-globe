// Frame-rate probe: node e2e/perf.mjs <base-url> [user:pass]
// Switches parts of the scene off one at a time to show what each costs.
import { chromium } from "@playwright/test";
const [base, auth] = process.argv.slice(2);
const separator = (auth ?? "").indexOf(":");
const [username, password] = [(auth ?? "").slice(0, separator), (auth ?? "").slice(separator + 1)];
const browser = await chromium.launch({ args: ["--use-angle=metal", "--ignore-gpu-blocklist", "--enable-webgl"] });
for (const deviceScaleFactor of [1, 2]) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor, httpCredentials: auth ? { username, password } : undefined });
  await page.goto(base);
  await page.waitForSelector("body[data-ready=true]", { timeout: 90000 });
  await page.waitForTimeout(12000);
  const fps = () => page.evaluate(() => new Promise((done) => { let n = 0; const t0 = performance.now(); const f = () => { n++; performance.now() - t0 < 3000 ? requestAnimationFrame(f) : done((n / 3).toFixed(0)); }; requestAnimationFrame(f); }));
  const step = async (label, change) => { if (change) { await page.evaluate(change); await page.waitForTimeout(1200); } console.log(`  ${label}: ${await fps()} fps`); };
  console.log(`screen density ${deviceScaleFactor}, rendering at ${await page.evaluate(() => window.orbitGlobe.globe.performance().pixelRatio)}x`);
  await step("everything on");
  await step("points off", () => { window.orbitGlobe.globe.points.show = false; });
  await step("+ sun glare off", () => { const s = window.orbitGlobe.globe.viewer.scene.postProcessStages; for (let i = 0; i < s.length; i++) s.get(i).enabled = false; });
  await step("+ sky off", () => { const s = window.orbitGlobe.globe.viewer.scene; s.skyBox.show = false; s.skyAtmosphere.show = false; });
  await step("+ ground atmosphere and lighting off", () => { const g = window.orbitGlobe.globe.viewer.scene.globe; g.showGroundAtmosphere = false; g.enableLighting = false; });
  await step("+ globe off", () => { window.orbitGlobe.globe.viewer.scene.globe.show = false; });
  await page.close();
}
await browser.close();
