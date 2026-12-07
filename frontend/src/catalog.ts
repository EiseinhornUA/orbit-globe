/** The merged catalogue as the backend serves it, plus filtering and labels. Pure code, no DOM. */

export interface SpaceObject {
  /** Position in the catalogue array; also the id of its point on the globe. */
  index: number;
  id: number;
  name: string;
  intl: string;
  type: string;
  status: string;
  owner: string;
  launch: string;
  site: string;
  rcs: number | null;
  orbit: string;
  family: string;
  tags: string[];
  src: string;
  /** Element-set epoch (UTC, ISO). Null when no public orbit exists. */
  epoch: string | null;
  n: number | null;
  e: number | null;
  i: number | null;
  raan: number | null;
  argp: number | null;
  ma: number | null;
  bstar: number | null;
  ndot: number | null;
  nddot: number | null;
  perigee: number | null;
  apogee: number | null;
  period: number | null;
  stale: number;
  /** When the orbit was last measured, if earlier than ``epoch`` (an orbit carried forward by calculation). */
  observed: string | null;
}

export interface RawCatalog {
  generated: string;
  fields: string[];
  objects: unknown[][];
  stats: Stats;
}

export interface Stats {
  generated: string;
  catalogued: number;
  drawn: number;
  drawn_catalogued: number;
  drawn_uncatalogued: number;
  no_orbit: number;
  /** Stand-ins for tracked objects whose orbits are not published. Never part of the counts above. */
  simulated?: number;
  /** Catalogued objects drawn on their real orbit at an invented position. Part of ``no_orbit``. */
  position_unknown?: number;
  /** Catalogued objects with no orbit information at all. */
  not_drawn?: number;
  analyst_objects_reported?: number;
  analyst_objects_published?: number;
  docked: number;
  stale: number;
  payloads_operational: number;
  catalogued_by_type: Record<string, number>;
  by_source: Record<string, number>;
  unreported?: {
    since: number;
    launches_counted: number;
    orbit_withheld: { in_orbit: number; ever: number; no_longer_in_orbit: number; by_owner: Record<string, number> };
    not_listed: { missing_pieces: number; simulated_in_orbit_p05: number; simulated_in_orbit_p95: number };
    estimate_in_orbit: { low: number; mid: number; high: number };
  };
}

/** Colour and filter group of an object. */
export type Category = "active" | "inactive" | "rocket" | "debris" | "unknown" | "shape" | "simulated";

export const CATEGORIES: { key: Category; label: string; color: string }[] = [
  { key: "active", label: "Working satellites", color: "#5fd0ff" },
  { key: "inactive", label: "Dead satellites", color: "#b9a7ff" },
  { key: "rocket", label: "Rocket bodies", color: "#ffd166" },
  { key: "debris", label: "Debris", color: "#ff7a59" },
  { key: "unknown", label: "Unidentified", color: "#c9d2dc" },
  { key: "shape", label: "Real orbit, position unknown", color: "#f28fd0" },
  { key: "simulated", label: "Simulated (unpublished)", color: "#7bd389" },
];

/** Source label of orbits whose size and tilt are real but whose position along them is invented. */
export const SHAPE_ONLY_SOURCE = "gcat-shape";

/** A real catalogued object drawn at a random place on its real orbit. */
export function positionUnknown(o: SpaceObject): boolean {
  return o.src === SHAPE_ONLY_SOURCE;
}

/** True when the point on the globe is where the object actually is. */
export function hasRealPosition(o: SpaceObject): boolean {
  return hasOrbit(o) && !isSimulated(o) && !positionUnknown(o);
}

/** Catalogue type of the invented stand-ins for unpublished analyst objects. */
export const SIMULATED_TYPE = "SIM";

export function isSimulated(o: SpaceObject): boolean {
  return o.type === SIMULATED_TYPE;
}

export const ORBIT_CLASSES: { key: string; label: string }[] = [
  { key: "LEO", label: "Low (below 2,000 km)" },
  { key: "MEO", label: "Medium" },
  { key: "GEO", label: "Geostationary" },
  { key: "HEO", label: "Highly elliptical" },
  { key: "HIGH", label: "Above geostationary" },
];

const OPERATIONAL = new Set(["+", "P", "B", "S", "X"]);

export const STATUS_LABEL: Record<string, string> = {
  "+": "Operational",
  "-": "Not operational",
  P: "Partly operational",
  B: "Backup",
  S: "Spare",
  X: "Extended mission",
  D: "Decayed",
  "?": "Unknown",
  "": "Not stated",
};

export const TYPE_LABEL: Record<string, string> = {
  PAY: "Satellite", "R/B": "Rocket body", DEB: "Debris", UNK: "Unidentified", SIM: "Simulated object",
};

/** Where an orbit came from, as shown on the details card. */
export const SOURCE_LABEL: Record<string, string> = {
  celestrak: "CelesTrak",
  "space-track": "Space-Track.org (USSPACECOM)",
  hobbyist: "hobbyist observers (Mike McCants' lists)",
  "hobbyist-forward": "hobbyist observers (Mike McCants' lists)",
  "gcat-shape": "GCAT (Jonathan McDowell), orbit size and tilt only",
};

/** SATCAT owner codes. Codes not listed here are shown as they are. */
export const OWNER_LABEL: Record<string, string> = {
  US: "United States", PRC: "China", CIS: "Russia / former USSR", UK: "United Kingdom", JPN: "Japan",
  FR: "France", IND: "India", GER: "Germany", CA: "Canada", IT: "Italy", ESA: "European Space Agency",
  SES: "SES (Luxembourg)", ITSO: "Intelsat", EUTE: "Eutelsat", SKOR: "South Korea", SPN: "Spain", ISRA: "Israel",
  ARGN: "Argentina", BRAZ: "Brazil", AUS: "Australia", UAE: "United Arab Emirates", TURK: "Türkiye",
  GLOB: "Globalstar", O3B: "O3b Networks", ORB: "Orbcomm", ISS: "International Space Station", NZ: "New Zealand",
  FIN: "Finland", NETH: "Netherlands", SWED: "Sweden", NOR: "Norway", DEN: "Denmark", SWTZ: "Switzerland",
  IRAN: "Iran", NKOR: "North Korea", TWN: "Taiwan", INDO: "Indonesia", SING: "Singapore", THAI: "Thailand",
  UKR: "Ukraine", BEL: "Belgium", LUXE: "Luxembourg", POL: "Poland", SAUD: "Saudi Arabia", EGYP: "Egypt",
  TBD: "Not yet assigned", FRIT: "France / Italy", AB: "Arabsat", EUME: "EUMETSAT", IM: "Inmarsat", NATO: "NATO",
};

/** SATCAT launch-site codes for the busiest sites. Others are shown as codes. */
export const SITE_LABEL: Record<string, string> = {
  AFETR: "Cape Canaveral / Kennedy, USA", AFWTR: "Vandenberg, USA", TYMSC: "Baikonur, Kazakhstan",
  PLMSC: "Plesetsk, Russia", JSC: "Jiuquan, China", XICLF: "Xichang, China", TAISC: "Taiyuan, China",
  WSC: "Wenchang, China", FRGUI: "Kourou, French Guiana", SRILR: "Sriharikota, India", TANSC: "Tanegashima, Japan",
  KSCUT: "Uchinoura, Japan", RLLB: "Mahia, New Zealand", WLPIS: "Wallops Island, USA", VOSTO: "Vostochny, Russia",
  KYMSC: "Kapustin Yar, Russia", SEAL: "Sea Launch platform", YSLA: "Yellow Sea platform", SEMLS: "Semnan, Iran",
  KODAK: "Kodiak, USA", YAVNE: "Palmachim, Israel", NSC: "Naro, South Korea", SCSLA: "South China Sea platform",
};

export function parseCatalog(raw: RawCatalog): SpaceObject[] {
  const { fields } = raw;
  return raw.objects.map((row, index) => {
    const object: Record<string, unknown> = { index };
    for (let f = 0; f < fields.length; f++) object[fields[f]] = row[f];
    return object as unknown as SpaceObject;
  });
}

export function hasOrbit(o: SpaceObject): boolean {
  return o.epoch !== null && o.n !== null;
}

export function categoryOf(o: SpaceObject): Category {
  if (positionUnknown(o)) return "shape";
  if (o.type === "PAY") return OPERATIONAL.has(o.status) ? "active" : "inactive";
  if (o.type === "R/B") return "rocket";
  if (o.type === "DEB") return "debris";
  if (isSimulated(o)) return "simulated";
  return "unknown";
}

export function isMilitary(o: SpaceObject): boolean {
  return o.tags.includes("military") || o.tags.includes("military-name");
}

export interface Filters {
  categories: Set<Category>;
  orbits: Set<string>;
  family: string;
  owner: string;
  militaryOnly: boolean;
  query: string;
}

export function defaultFilters(): Filters {
  return {
    categories: new Set(CATEGORIES.map((c) => c.key)),
    orbits: new Set(ORBIT_CLASSES.map((c) => c.key)),
    family: "",
    owner: "",
    militaryOnly: false,
    query: "",
  };
}

export function matchesQuery(o: SpaceObject, query: string): boolean {
  const q = query.trim().toUpperCase();
  if (!q) return true;
  return o.name.toUpperCase().includes(q) || String(o.id) === q || o.intl.toUpperCase() === q;
}

export function matches(o: SpaceObject, f: Filters): boolean {
  return (
    f.categories.has(categoryOf(o)) &&
    (o.orbit === "" || f.orbits.has(o.orbit)) &&
    (f.family === "" || o.family === f.family) &&
    (f.owner === "" || o.owner === f.owner) &&
    (!f.militaryOnly || isMilitary(o)) &&
    // Simulated objects have no identity, so a search never matches them.
    (isSimulated(o) ? f.query.trim() === "" : matchesQuery(o, f.query))
  );
}

/** Values with counts for a dropdown, most common first. */
export function countBy(objects: SpaceObject[], key: (o: SpaceObject) => string): [string, number][] {
  const counts = new Map<string, number>();
  for (const o of objects) {
    const value = key(o);
    if (value) counts.set(value, (counts.get(value) ?? 0) + 1);
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1]);
}

export function ageInDays(epoch: string, nowMs: number): number {
  return (nowMs - Date.parse(epoch + "Z")) / 86_400_000;
}

export const formatInt = (n: number): string => n.toLocaleString("en-US");
