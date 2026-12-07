/** Wires the catalogue, the propagation worker, the globe and the controls together. */
import "cesium/Build/Cesium/Widgets/widgets.css";
import "./style.css";
import {
  CATEGORIES, ORBIT_CLASSES, OWNER_LABEL, SITE_LABEL, SOURCE_LABEL, STATUS_LABEL, TYPE_LABEL, ageInDays, categoryOf,
  countBy, defaultFilters, formatInt, hasOrbit, hasRealPosition, isMilitary, isSimulated, matches, matchesQuery,
  parseCatalog, positionUnknown,
  type Category, type RawCatalog, type SpaceObject, type Stats,
} from "./catalog";
import { Globe, type BaseLayerKey } from "./globe";
import { startHud } from "./hud";
import type { Elements } from "./propagation";
import type { WorkerReply, WorkerRequest } from "./propagator.worker";

const SPEEDS = [0, 1, 10, 60, 300];
const MAX_RESULTS = 40;
/** Longest list the panel renders at once (the "no public orbit" list). */
const MAX_LISTED = 1500;
const ORBIT_REFRESH_MS = 2000;

const $ = <T extends HTMLElement>(id: string): T => document.getElementById(id) as T;
const el = <K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = ""): HTMLElementTagNameMap[K] => {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
};

const globe = new Globe($("globe"));
const worker = new Worker(new URL("./propagator.worker.ts", import.meta.url), { type: "module" });
const send = (message: WorkerRequest): void => worker.postMessage(message);

const filters = defaultFilters();
let objects: SpaceObject[] = [];
let stats: Stats;
let selected = -1;
let lastOrbitRequest = 0;
/** Objects with orbit data that cannot be turned into a position. Known after the first propagation pass. */
let unplaceable = new Set<number>();

async function start(): Promise<void> {
  let raw: RawCatalog;
  try {
    const reply = await fetch("/api/catalog");
    if (!reply.ok) throw new Error(`HTTP ${reply.status}`);
    raw = (await reply.json()) as RawCatalog;
  } catch (error) {
    $("counter").textContent = `The catalogue could not be loaded (${(error as Error).message}). Reload the page to try again.`;
    return;
  }
  objects = parseCatalog(raw);
  stats = raw.stats;

  globe.setObjects(objects);
  globe.onPick = (index) => select(index, false);
  buildControls();
  renderStats();
  applyFilters();

  worker.onmessage = (event: MessageEvent<WorkerReply>) => onWorker(event.data);
  send({ type: "init", elements: objects.map(toElements) });
  setInterval(renderClock, 250);
  startHud(globe.viewer.scene, $("hud"), () => globe.performance());
  void loadBakedLayers();
}

function toElements(o: SpaceObject): Elements | null {
  if (!hasOrbit(o)) return null;
  return {
    id: o.id, name: o.name, intl: o.intl, epoch: o.epoch!, n: o.n!, e: o.e!, i: o.i!, raan: o.raan!, argp: o.argp!,
    ma: o.ma!, bstar: o.bstar ?? 0, ndot: o.ndot ?? 0, nddot: o.nddot ?? 0,
  };
}

// One propagation pass is in flight or scheduled at any time, never more.
let tickInFlight = false;
let tickWanted = false;
let tickTimer: ReturnType<typeof setTimeout> | undefined;

function onWorker(reply: WorkerReply): void {
  if (reply.type === "ready") {
    requestTick();
  } else if (reply.type === "states") {
    tickInFlight = false;
    globe.applyStates(reply.time, reply.states, reply.selected, reply.selectedSpeed);
    if (document.body.dataset.ready !== "true") {
      unplaceable = globe.unplaceable(objects.filter(hasOrbit).map((o) => o.index));
      renderCounts();                        // the counts must not include points that cannot be drawn
      applyFilters();
      document.body.dataset.ready = "true";
    }
    // At real-time speed one pass per second is plenty; faster clocks need back-to-back passes.
    const speed = Math.abs(globe.viewer.clock.multiplier);
    if (tickWanted) requestTick();
    else tickTimer = setTimeout(requestTick, speed <= 1 ? 1000 : 0);
  } else if (reply.type === "orbit" && reply.index === selected) {
    globe.setOrbit(reply.points);
  }
}

/** Ask for a pass now. While one is running, the request is remembered and sent when it returns. */
function requestTick(): void {
  clearTimeout(tickTimer);
  if (tickInFlight) {
    tickWanted = true;
    return;
  }
  tickInFlight = true;
  tickWanted = false;
  send({ type: "tick", time: globe.now(), selected });
}

/** Jump the simulation to a moment (milliseconds since the Unix epoch) and recompute positions at once. */
function jumpTo(ms: number): void {
  globe.setTime(ms);
  requestTick();
}

function requestOrbit(): void {
  const o = objects[selected];
  if (!o || !hasOrbit(o)) return;
  lastOrbitRequest = performance.now();
  send({ type: "orbit", index: selected, time: globe.now() });
}

// ---------- filters ----------

function applyFilters(): void {
  const visible = new Uint8Array(objects.length);
  let shown = 0;
  let unknown = 0;
  let simulated = 0;
  for (const o of objects) {
    if (hasOrbit(o) && !unplaceable.has(o.index) && matches(o, filters)) {
      visible[o.index] = 1;
      if (isSimulated(o)) simulated++;
      else if (positionUnknown(o)) unknown++;
      else shown++;
    }
  }
  globe.setVisible(visible);
  let uncomputable = 0;
  for (const index of unplaceable) if (hasRealPosition(objects[index])) uncomputable++;
  const counter = $("counter");
  counter.replaceChildren(
    "Showing ", el("b", formatInt(shown)), ` of ${formatInt(stats.drawn - uncomputable)} real positions`,
    unknown ? ` + ${formatInt(unknown)} on a real orbit, position unknown` : "",
    simulated ? ` + ${formatInt(simulated)} simulated` : "",
    " = ", el("b", formatInt(shown + unknown + simulated)), " points",
  );
  counter.dataset.shown = String(shown);
  counter.dataset.uncomputable = String(uncomputable);
  counter.dataset.unknown = String(unknown);
  counter.dataset.simulated = String(simulated);
}

function buildControls(): void {
  const drawn = objects.filter(hasRealPosition);

  for (const c of CATEGORIES) {
    const swatch = el("i", "", "swatch");
    swatch.style.background = c.color;
    const label = el("span");
    label.append(swatch, c.label);
    $("filter-categories").append(checkRow(`cat-${c.key}`, label, (on) => {
      on ? filters.categories.add(c.key as Category) : filters.categories.delete(c.key as Category);
    }));
  }
  for (const c of ORBIT_CLASSES) {
    $("filter-orbits").append(checkRow(`orbit-${c.key}`, el("span", c.label), (on) => {
      on ? filters.orbits.add(c.key) : filters.orbits.delete(c.key);
    }));
  }

  fillSelect($<HTMLSelectElement>("filter-family"), "All", countBy(drawn, (o) => o.family), (v) => v);
  fillSelect($<HTMLSelectElement>("filter-owner"), "All", countBy(drawn, (o) => o.owner), (v) => OWNER_LABEL[v] ?? v);
  $<HTMLSelectElement>("filter-family").onchange = (e) => { filters.family = (e.target as HTMLSelectElement).value; applyFilters(); };
  $<HTMLSelectElement>("filter-owner").onchange = (e) => { filters.owner = (e.target as HTMLSelectElement).value; applyFilters(); };

  renderCounts();
  $<HTMLInputElement>("filter-military").onchange = (e) => {
    filters.militaryOnly = (e.target as HTMLInputElement).checked;
    applyFilters();
  };

  const searchable = objects.filter((o) => !isSimulated(o));
  $<HTMLInputElement>("search").oninput = (e) => renderResults(searchable, (e.target as HTMLInputElement).value);
  $("show-no-orbit").onclick = () => renderResults(objects.filter((o) => !hasOrbit(o)), "", true);

  $<HTMLSelectElement>("base-layer").onchange = (e) => globe.setBaseLayer((e.target as HTMLSelectElement).value as BaseLayerKey);
  $<HTMLInputElement>("toggle-sun").onchange = (e) => globe.setSunLighting((e.target as HTMLInputElement).checked);
  $<HTMLInputElement>("toggle-night").onchange = (e) => globe.setNightLights((e.target as HTMLInputElement).checked);

  $("panel-toggle").onclick = () => {
    const collapsed = $("panel").classList.toggle("collapsed");
    $("panel-toggle").textContent = collapsed ? "Controls" : "Hide";
    $("panel-toggle").setAttribute("aria-expanded", String(!collapsed));
  };

  for (const speed of SPEEDS) {
    const button = el("button", speed === 0 ? "Pause" : `×${speed}`);
    button.type = "button";
    button.setAttribute("aria-pressed", String(speed === 1));
    button.onclick = () => {
      globe.setSpeed(speed);
      for (const b of $("speeds").children) b.setAttribute("aria-pressed", String(b === button));
    };
    $("speeds").append(button);
  }
  $("time-now").onclick = () => jumpTo(Date.now());
}

/** The numbers beside the switches: how many points each one controls. Points that cannot be drawn are left out. */
function renderCounts(): void {
  const placed = objects.filter((o) => hasOrbit(o) && !unplaceable.has(o.index));
  const real = placed.filter(hasRealPosition);
  const byCategory = new Map(countBy(placed, categoryOf));
  const byOrbit = new Map(countBy(real, (o) => o.orbit));
  for (const c of CATEGORIES) $(`count-cat-${c.key}`).textContent = formatInt(byCategory.get(c.key) ?? 0);
  for (const c of ORBIT_CLASSES) $(`count-orbit-${c.key}`).textContent = formatInt(byOrbit.get(c.key) ?? 0);
  $("military-count").textContent = formatInt(real.filter(isMilitary).length);
}

function checkRow(id: string, label: HTMLElement, onChange: (on: boolean) => void): HTMLLabelElement {
  const row = el("label", "", "check");
  const input = el("input");
  input.type = "checkbox";
  input.checked = true;
  input.id = id;
  input.onchange = () => { onChange(input.checked); applyFilters(); };
  const count = el("small");
  count.id = `count-${id}`;
  row.append(input, label, count);
  return row;
}

function fillSelect(select: HTMLSelectElement, allLabel: string, counts: [string, number][], label: (v: string) => string): void {
  select.append(new Option(allLabel, ""));
  for (const [value, count] of counts) select.append(new Option(`${label(value)} (${formatInt(count)})`, value));
}

// ---------- search ----------

function renderResults(pool: SpaceObject[], query: string, listAll = false): void {
  const list = $("results");
  list.replaceChildren();
  if (!listAll && query.trim().length < 2) return;
  const found = pool.filter((o) => matchesQuery(o, query));
  const limit = listAll ? MAX_LISTED : MAX_RESULTS;
  for (const o of found.slice(0, limit)) {
    const button = el("button");
    button.type = "button";
    button.append(el("span", o.name), el("small", hasOrbit(o) ? String(o.id) : `${o.id} · no public orbit`));
    button.onclick = () => select(o.index, true);
    const item = el("li");
    item.append(button);
    list.append(item);
  }
  if (found.length === 0) {
    list.append(el("li", "Nothing in the catalogue matches.", "note"));
  } else if (found.length > limit) {
    const more = formatInt(found.length - limit);
    list.append(el("li", listAll
      ? `${more} more not listed. Search by name or number to find a particular one.`
      : `${more} more. Type more letters to narrow it down.`, "note"));
  }
}

// ---------- selection and details card ----------

function select(index: number, fly: boolean): void {
  selected = index;
  const o = objects[index];
  globe.select(index, o?.name ?? "");
  if (!o) {
    $("card").hidden = true;
    return;
  }
  renderCard(o);
  requestOrbit();
  requestTick();
  if (fly) globe.flyTo(index);
}

function row(list: HTMLElement, term: string, value: string, testId = ""): void {
  const dd = el("dd", value);
  if (testId) dd.dataset.testid = testId;
  list.append(el("dt", term), dd);
}

function renderCard(o: SpaceObject): void {
  const card = $("card");
  card.hidden = false;
  card.dataset.id = String(o.id);
  const close = el("button", "×", "close");
  close.type = "button";
  close.setAttribute("aria-label", "Close details");
  close.onclick = () => select(-1, false);

  if (isSimulated(o)) {
    renderSimulatedCard(card, close, o);
    return;
  }

  const identity = el("dl");
  row(identity, "NORAD number", String(o.id));
  row(identity, "International designator", o.intl || "Not stated");
  row(identity, "Status", o.type === "PAY" ? STATUS_LABEL[o.status] ?? o.status : "Not applicable");
  row(identity, "Owner", OWNER_LABEL[o.owner] ?? (o.owner || "Not stated"));
  row(identity, "Launched", o.launch || "Not stated");
  row(identity, "Launch site", o.site ? `${SITE_LABEL[o.site] ?? o.site}${SITE_LABEL[o.site] ? ` (${o.site})` : ""}` : "Not stated");
  row(identity, "Radar size", o.rcs !== null ? `${o.rcs} m²` : "Not published");

  const orbit = el("dl");
  const km = (v: number | null): string => (v === null ? "Not published" : `${formatInt(Math.round(v))} km`);
  row(orbit, "Orbit class", ORBIT_CLASSES.find((c) => c.key === o.orbit)?.label ?? "Not known");
  row(orbit, "Lowest point", km(o.perigee));
  row(orbit, "Highest point", km(o.apogee));
  row(orbit, "Inclination", o.i === null ? "Not published" : `${o.i.toFixed(2)}°`);
  row(orbit, "One revolution", o.period === null ? "Not published" : `${o.period.toFixed(1)} min`);

  card.replaceChildren(close, el("h2", o.name), el("p", `${TYPE_LABEL[o.type] ?? o.type}${o.family ? ` · ${o.family}` : ""}`, "kind"),
    el("h3", "Identity"), identity, el("h3", "Orbit"), orbit);

  if (hasOrbit(o)) {
    if (positionUnknown(o)) {
      card.append(el("p", "No source has a current position for this object. Its orbit's size and tilt are real (from Jonathan McDowell's GCAT); the point is placed at a random spot on that orbit.", "warn"));
      appendTags(card, o);
      return;
    }
    if (!unplaceable.has(o.index)) {
      const live = el("dl");
      live.id = "live";
      card.append(el("h3", "Right now"), live);
    }
    const age = ageInDays(o.observed ?? o.epoch!, Date.now());
    const measured = age < 1 ? `${Math.max(1, Math.round(age * 24))} h` : `${formatInt(Math.round(age))} days`;
    const carried = o.observed ? " and carried forward to today by calculation" : "";
    card.append(el("p", `Orbit data from ${SOURCE_LABEL[o.src] ?? o.src}, measured ${measured} ago${carried}.`, "fine"));
    if (unplaceable.has(o.index)) {
      card.append(el("p", "This orbit data is too old to work out a position from, so the object is not drawn.", "warn"));
    }
    if (o.src.startsWith("hobbyist")) {
      card.append(el("p", "The official orbit of this object is withheld. This one was worked out by amateur observers and is less exact.", "warn"));
    }
    if (o.stale) card.append(el("p", "This orbit data is over 30 days old, so the position shown may be far off.", "warn"));
    renderLive();
  } else {
    card.append(el("p", "None of the app's sources has a current orbit for this object, so it is counted but not drawn.", "warn"));
  }
  appendTags(card, o);
}

function appendTags(card: HTMLElement, o: SpaceObject): void {
  if (!o.tags.length) return;
  const tags = el("div", "", "tags");
  for (const tag of o.tags) tags.append(el("span", tag === "military-name" ? "military (by name)" : tag, "tag"));
  card.append(tags);
}

function renderSimulatedCard(card: HTMLElement, close: HTMLElement, o: SpaceObject): void {
  const reported = formatInt(stats.analyst_objects_reported ?? 0);
  const published = formatInt(stats.analyst_objects_published ?? 0);
  const orbit = el("dl");
  row(orbit, "Orbit class", ORBIT_CLASSES.find((c) => c.key === o.orbit)?.label ?? "Not known");
  row(orbit, "Lowest point", `${formatInt(Math.round(o.perigee ?? 0))} km`);
  row(orbit, "Highest point", `${formatInt(Math.round(o.apogee ?? 0))} km`);
  card.replaceChildren(
    close, el("h2", "Simulated object"), el("p", "Not a real position", "kind"),
    el("p", `Space-Track reports about ${reported} "analyst objects": things its radars track but cannot yet tie to a launch. It publishes orbits for ${published} of them. This point stands in for one of the rest.`),
    el("p", "Its orbit is copied from a published analyst object and turned and shifted at random. The number of these points is meaningful; where each one is, is not.", "warn"),
    el("h3", "Invented orbit"), orbit,
  );
}

function renderLive(): void {
  const live = document.getElementById("live");
  const state = live && globe.liveState(selected);
  if (!live || !state) return;
  const lat = `${Math.abs(state.latitude).toFixed(2)}° ${state.latitude >= 0 ? "N" : "S"}`;
  const lon = `${Math.abs(state.longitude).toFixed(2)}° ${state.longitude >= 0 ? "E" : "W"}`;
  live.replaceChildren();
  row(live, "Over", `${lat}, ${lon}`);
  row(live, "Altitude", `${formatInt(Math.round(state.altitudeKm))} km`, "altitude");
  row(live, "Speed", Number.isNaN(state.speedKmS) ? "…" : `${state.speedKmS.toFixed(2)} km/s`, "speed");
  row(live, "Light", state.inShadow ? "In the Earth's shadow" : "In sunlight", "light");
}

// ---------- stats, clock, baked layers ----------

function renderStats(): void {
  const list = $("stats");
  row(list, "Catalogued in orbit", formatInt(stats.catalogued), "stat-catalogued");
  row(list, "Drawn at a real position", formatInt(stats.drawn), "stat-drawn");
  // Catalogues built before these counts existed are still readable.
  row(list, "Real orbit, position unknown", formatInt(stats.position_unknown ?? 0), "stat-position-unknown");
  row(list, "Not drawn, nothing known", formatInt(stats.not_drawn ?? stats.no_orbit), "stat-not-drawn");
  if (stats.analyst_objects_reported) {
    row(list, "Analyst objects, per Space-Track", `about ${formatInt(stats.analyst_objects_reported)}`);
    row(list, "of those, published and drawn", formatInt(stats.analyst_objects_published ?? 0));
    row(list, "of those, simulated here", formatInt(stats.simulated ?? 0), "stat-simulated");
  }
  row(list, "Orbit data over 30 days old", formatInt(stats.stale));
  const u = stats.unreported;
  if (u) {
    row(list, `Launches counted since ${u.since}`, formatInt(u.launches_counted));
    row(list, "Orbit withheld, still in orbit", formatInt(u.orbit_withheld.in_orbit));
    row(list, "Unlisted pieces, simulated in orbit", `${u.not_listed.simulated_in_orbit_p05}–${u.not_listed.simulated_in_orbit_p95}`);
    row(list, "Estimated unreported in orbit", `${formatInt(u.estimate_in_orbit.low)}–${formatInt(u.estimate_in_orbit.high)}`);
  }
  $("show-no-orbit").textContent = `List the ${formatInt(stats.not_drawn ?? stats.no_orbit)} objects that are not drawn`;
  const sources = Object.keys(stats.by_source).map((s) => SOURCE_LABEL[s] ?? s);
  $("sources").textContent = `Orbit data: ${sources.join("; ")}. Orbit shapes where no position is known: GCAT by Jonathan McDowell (CC-BY). Catalogue: CelesTrak SATCAT. Updated ${stats.generated.slice(0, 16).replace("T", " ")} UTC.`;
}

function renderClock(): void {
  $("clock").textContent = new Date(globe.now()).toISOString().slice(0, 19).replace("T", " ") + " UTC";
  renderLive();
  if (selected >= 0 && performance.now() - lastOrbitRequest > ORBIT_REFRESH_MS) requestOrbit();
}

/** Layers baked on the server are optional: each is used only when its manifest exists. */
async function loadBakedLayers(): Promise<void> {
  const reply = await fetch("/api/layers").catch(() => undefined);
  if (!reply?.ok) return;
  const manifest = (await reply.json()) as { night?: { maxLevel: number }; clouds?: { maxLevel: number; date: string } };
  if (manifest.night) {
    globe.setNightSource("/tiles/night/{z}/{x}/{y}.png", manifest.night.maxLevel, "Night lights: NASA Black Marble, upscaled");
  }
  if (manifest.clouds) {
    const { maxLevel, date } = manifest.clouds;
    $("toggle-clouds-row").hidden = false;
    $("clouds-date").textContent = date;
    $<HTMLInputElement>("toggle-clouds").onchange = (e) => globe.setOverlay(
      "clouds", (e.target as HTMLInputElement).checked, "/tiles/clouds/{z}/{x}/{y}.png", maxLevel,
      `Clouds: NASA VIIRS, ${date}`, 0.9);
  }
}

// Hooks for the end-to-end tests.
Object.assign(window, {
  orbitGlobe: {
    globe,
    indexOfId: (id: number) => objects.findIndex((o) => o.id === id),
    screenPosition: (id: number) => globe.screenPosition(objects.findIndex((o) => o.id === id)),
    jumpTo,
    lookAt: (longitude: number, latitude: number, heightMetres: number) => globe.lookAt(longitude, latitude, heightMetres),
    tilt: (longitude: number, latitude: number, heightMetres: number, headingDeg: number, pitchDeg: number) =>
      globe.lookAt(longitude, latitude, heightMetres, headingDeg, pitchDeg),
  },
});

void start();
