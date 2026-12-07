import { expect, test, type Page } from "@playwright/test";
import { PNG } from "pngjs";

const ISS = 25544;
const number = (text: string | null): number => Number((text ?? "").replace(/[^0-9.]/g, ""));

interface Hooks {
  orbitGlobe: {
    jumpTo(ms: number): void;
    screenPosition(id: number): { x: number; y: number } | undefined;
    lookAt(longitude: number, latitude: number, heightMetres: number): void;
  };
}

async function open(page: Page): Promise<void> {
  await page.goto("/");
  await page.waitForSelector("body[data-ready=true]", { timeout: 90_000 });
}

async function selectIss(page: Page): Promise<void> {
  await page.fill("#search", "ISS (ZARYA)");
  await page.getByTestId("results").getByRole("button").first().click();
  await expect(page.getByTestId("card")).toBeVisible();
}

/** Mean brightness (0-255) of a square at the centre of the globe canvas. */
async function centreBrightness(page: Page): Promise<number> {
  const png = PNG.sync.read(await page.screenshot({ clip: { x: 820, y: 400, width: 100, height: 100 } }));
  let sum = 0;
  for (let i = 0; i < png.data.length; i += 4) sum += (png.data[i] + png.data[i + 1] + png.data[i + 2]) / 3;
  return sum / (png.data.length / 4);
}

test("the counter matches the catalogue the server reports", async ({ page, request }) => {
  const stats = await (await request.get("/api/stats")).json();
  await open(page);
  expect(stats.drawn_catalogued + stats.position_unknown + stats.not_drawn).toBe(stats.catalogued);
  const counter = page.getByTestId("counter");
  // A handful of very old orbits cannot be turned into a position; they are reported, not counted as shown.
  const shown = Number(await counter.getAttribute("data-shown"));
  const uncomputable = Number(await counter.getAttribute("data-uncomputable"));
  expect(shown + uncomputable).toBe(stats.drawn);
  expect(uncomputable).toBeLessThan(50);
  await expect(counter).toHaveAttribute("data-unknown", String(stats.position_unknown));
  expect(number(await page.getByTestId("stat-catalogued").textContent())).toBe(stats.catalogued);
  expect(number(await page.getByTestId("stat-position-unknown").textContent())).toBe(stats.position_unknown);
  expect(number(await page.getByTestId("stat-not-drawn").textContent())).toBe(stats.not_drawn);
  expect(stats.catalogued).toBeGreaterThan(30_000);
  // Simulated stand-ins are shown but never mixed into the real counts.
  await expect(page.getByTestId("counter")).toHaveAttribute("data-simulated", String(stats.simulated));
  expect(number(await page.getByTestId("stat-simulated").textContent())).toBe(stats.simulated);
});

test("simulated objects can be switched off and say what they are when clicked", async ({ page }) => {
  await open(page);
  const counter = page.getByTestId("counter");
  expect(Number(await counter.getAttribute("data-simulated"))).toBeGreaterThan(10_000);
  const real = await counter.getAttribute("data-shown");

  await page.uncheck("#cat-simulated");
  await expect(counter).toHaveAttribute("data-simulated", "0");
  await expect(counter).toHaveAttribute("data-shown", real!);       // real objects untouched

  await page.fill("#search", "Simulated");
  await expect(page.getByTestId("results")).toContainText("Nothing in the catalogue matches");
});

test("an object with a known orbit but no known position says so on its card", async ({ page, request }) => {
  const catalogue = await (await request.get("/api/catalog")).json();
  const field = (name: string): number => catalogue.fields.indexOf(name);
  const example = catalogue.objects.find((o: unknown[]) => o[field("src")] === "gcat-shape");
  test.skip(!example, "no such objects in this catalogue");
  await open(page);

  await page.fill("#search", String(example[field("id")]));
  await page.getByTestId("results").getByRole("button").first().click();
  const card = page.getByTestId("card");
  await expect(card).toContainText(String(example[field("name")]));
  await expect(card).toContainText("random spot on that orbit");
  await expect(page.getByTestId("altitude")).toHaveCount(0);       // no live position is claimed

  // The group has its own switch and its own count.
  const counter = page.getByTestId("counter");
  await expect(counter).toHaveAttribute("data-unknown", String(catalogue.stats.position_unknown));
  await page.uncheck("#cat-shape");
  await expect(counter).toHaveAttribute("data-unknown", "0");
});

test("the status line at the bottom shows frame rate and memory", async ({ page }) => {
  await open(page);
  const hud = page.getByTestId("hud");
  await expect(hud).toContainText("fps", { timeout: 5_000 });
  await expect(hud).toContainText(/GPU memory \d+ (MB|GB)/);
  expect(Number(await hud.getAttribute("data-fps"))).toBeGreaterThan(0);
  // Textures, buffers and the screen together: at least tens of megabytes once the globe is drawn.
  expect(Number(await hud.getAttribute("data-gpu-memory"))).toBeGreaterThan(20 * 1024 ** 2);
  const box = await hud.boundingBox();
  expect(box!.y + box!.height).toBeGreaterThan(900 - 40);             // at the bottom of the window
});

test("searching for the ISS shows its details at the right height and speed", async ({ page }) => {
  await open(page);
  await selectIss(page);
  const card = page.getByTestId("card");
  await expect(card).toContainText("25544");
  await expect(card).toContainText("1998-067A");
  await expect(page.getByTestId("speed")).toContainText("km/s", { timeout: 15_000 });
  const altitude = number(await page.getByTestId("altitude").textContent());
  const speed = number(await page.getByTestId("speed").textContent());
  expect(altitude).toBeGreaterThan(370);
  expect(altitude).toBeLessThan(450);
  expect(speed).toBeGreaterThan(7.5);
  expect(speed).toBeLessThan(7.8);
});

test("clicking a point on the globe opens the card for the object there", async ({ page }) => {
  await open(page);
  await selectIss(page);                       // flies the camera above the ISS
  await page.waitForTimeout(3000);
  await page.getByRole("button", { name: "Close details" }).click();
  await expect(page.getByTestId("card")).toBeHidden();

  const spot = await page.evaluate((id) => (window as unknown as Hooks).orbitGlobe.screenPosition(id), ISS);
  expect(spot, "the ISS should be on screen after flying to it").toBeTruthy();
  await page.mouse.click(spot!.x, spot!.y);

  // Visiting craft docked to the station share its position, so any of them may be the one picked.
  await expect(page.getByTestId("card")).toBeVisible();
  await expect(page.getByTestId("altitude")).toBeVisible();
  const altitude = number(await page.getByTestId("altitude").textContent());
  expect(altitude).toBeGreaterThan(370);
  expect(altitude).toBeLessThan(450);
});

test("filters change how many objects are shown", async ({ page }) => {
  await open(page);
  const shown = async (): Promise<number> => Number(await page.getByTestId("counter").getAttribute("data-shown"));
  const all = await shown();
  const debris = number(await page.locator("label:has(#cat-debris) small").textContent());
  expect(debris).toBeGreaterThan(1000);

  await page.uncheck("#cat-debris");
  expect(await shown()).toBe(all - debris);
  await page.check("#cat-debris");

  const military = number(await page.locator("#military-count").textContent());
  await page.check("#filter-military");
  expect(await shown()).toBe(military);
  await page.uncheck("#filter-military");

  await page.selectOption("#filter-family", "Starlink");
  expect(await shown()).toBeGreaterThan(5000);
  expect(await shown()).toBeLessThan(all);
});

test("zooming to street level loads the deepest map tiles", async ({ page }) => {
  await open(page);
  const deepTile = page.waitForResponse(
    (r) => /World_Imagery\/MapServer\/tile\/1[6-9]\//.test(r.url()) && r.status() === 200, { timeout: 60_000 });
  // 400 m above the City of Arts and Sciences, Valencia.
  await page.evaluate(() => (window as unknown as Hooks).orbitGlobe.lookAt(-0.3496, 39.4561, 400));
  await deepTile;
});

test("the side of the Earth facing away from the Sun is dark", async ({ page }) => {
  await open(page);
  // The camera starts above longitude 0, so 12:00 UTC is midday below it and 00:00 UTC is midnight.
  const at = (hourUtc: number): Promise<void> => page.evaluate(
    (hour) => (window as unknown as Hooks).orbitGlobe.jumpTo(new Date().setUTCHours(hour, 0, 0, 0)), hourUtc);
  await page.uncheck("#cat-active");            // points would brighten the sample
  for (const id of ["#cat-inactive", "#cat-rocket", "#cat-debris", "#cat-unknown", "#cat-shape", "#cat-simulated"]) await page.uncheck(id);

  await at(12);
  await page.waitForTimeout(8000);
  const day = await centreBrightness(page);
  await at(0);
  await page.waitForTimeout(4000);
  const night = await centreBrightness(page);

  expect(day).toBeGreaterThan(40);
  expect(night).toBeLessThan(day / 3);
});
