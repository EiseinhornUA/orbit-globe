// Manual visual check of several views: node e2e/views.mjs <base-url> <out-dir> [user:pass]
import { chromium } from "@playwright/test";
const [base, out, auth] = process.argv.slice(2);
const separator = (auth ?? "").indexOf(":");   // the password itself may contain colons
const [username, password] = [(auth ?? "").slice(0, separator), (auth ?? "").slice(separator + 1)];
const browser = await chromium.launch({ args: ["--use-angle=metal", "--ignore-gpu-blocklist", "--enable-webgl"] });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, httpCredentials: auth ? { username, password } : undefined });
const errors = [];
page.on("console", (m) => { if (m.type() === "error") errors.push(m.text().slice(0, 300)); });
page.on("pageerror", (e) => errors.push("PAGEERROR " + e.message.slice(0, 300)));
await page.goto(base);
await page.waitForSelector("body[data-ready=true]", { timeout: 90000 });
const hooks = (fn, ...args) => page.evaluate(fn, ...args);
const shot = async (name, wait = 9000) => { await page.waitForTimeout(wait); await page.screenshot({ path: `${out}/${name}.png` }); };

await shot("g1-default");
await hooks(() => { window.orbitGlobe.jumpTo(new Date().setUTCHours(11, 0, 0, 0)); });
await page.fill("#search", "ISS (ZARYA)");
await page.click("#results button");
await shot("g2-iss-orbit", 7000);
await page.click("#panel-toggle");
await hooks(() => window.orbitGlobe.lookAt(0, -89.9, 3.5e6));
await shot("g3-south-pole");
await hooks(() => { window.orbitGlobe.jumpTo(new Date(Date.UTC(2026, 5, 21, 12)).getTime()); window.orbitGlobe.lookAt(0, 89.9, 3.5e6); });
await shot("g4-north-pole-june");
await hooks(() => { window.orbitGlobe.jumpTo(new Date().setUTCHours(22, 0, 0, 0)); window.orbitGlobe.lookAt(12, 46, 9.5e6); });
await shot("g5-europe-night");
await hooks(() => window.orbitGlobe.lookAt(4.4, 51.0, 4.5e5));
await shot("g6-benelux-night-low", 12000);
console.log("performance:", await page.textContent("#performance"));
console.log("errors:", errors.slice(0, 10));
await browser.close();
