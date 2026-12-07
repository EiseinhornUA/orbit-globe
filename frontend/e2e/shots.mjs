// Manual visual check: node e2e/shots.mjs <base-url> <out-dir> [user:pass]
import { chromium } from "@playwright/test";
const [base, out, auth] = process.argv.slice(2);
const separator = (auth ?? "").indexOf(":");   // the password itself may contain colons
const [username, password] = [(auth ?? "").slice(0, separator), (auth ?? "").slice(separator + 1)];
const browser = await chromium.launch({ args: ["--use-angle=metal", "--ignore-gpu-blocklist", "--enable-webgl"] });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, httpCredentials: auth ? { username, password } : undefined });
const errors = [];
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
page.on("pageerror", (e) => errors.push("PAGEERROR " + e.message));
page.on("requestfailed", (r) => errors.push("FAILED " + r.url().slice(0, 120)));
await page.goto(base);
await page.waitForSelector("body[data-ready=true]", { timeout: 90000 });
await page.waitForTimeout(9000);
await page.screenshot({ path: `${out}/1-globe.png` });
// Same view at local noon, so the day side, the terminator and the Sun glare can be judged.
await page.evaluate(() => window.orbitGlobe.jumpTo(new Date().setUTCHours(9, 0, 0, 0)));
await page.waitForTimeout(7000);
await page.screenshot({ path: `${out}/1b-day.png` });
console.log("counter:", await page.textContent("#counter"));
await page.fill("#search", "ISS (ZARYA)");
await page.click("#results button");
await page.waitForTimeout(6000);
await page.screenshot({ path: `${out}/2-iss.png` });
console.log("card:", (await page.textContent("#card")).slice(0, 600));
const fps = await page.evaluate(() => new Promise((res) => { let n = 0; const t0 = performance.now(); const f = () => { n++; performance.now() - t0 < 3000 ? requestAnimationFrame(f) : res(n / 3); }; requestAnimationFrame(f); }));
console.log("fps:", fps.toFixed(1));
console.log("errors:", errors.slice(0, 12));
await browser.close();
