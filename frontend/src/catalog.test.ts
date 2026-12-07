import { describe, expect, it } from "vitest";
import {
  ageInDays, categoryOf, countBy, defaultFilters, hasOrbit, hasRealPosition, isMilitary, matches, matchesQuery,
  parseCatalog,
  type RawCatalog, type SpaceObject,
} from "./catalog";

const FIELDS = [
  "id", "name", "intl", "type", "status", "owner", "launch", "site", "rcs", "orbit", "family", "tags", "src", "epoch",
  "n", "e", "i", "raan", "argp", "ma", "bstar", "ndot", "nddot", "perigee", "apogee", "period", "stale", "observed",
];

function row(over: Partial<SpaceObject>): unknown[] {
  const base: Record<string, unknown> = {
    id: 1, name: "SAT", intl: "2020-001A", type: "PAY", status: "+", owner: "US", launch: "2020-01-01", site: "AFETR",
    rcs: 1, orbit: "LEO", family: "", tags: [], src: "celestrak", epoch: "2026-12-06T00:00:00", n: 15, e: 0.001,
    i: 53, raan: 0, argp: 0, ma: 0, bstar: 0, ndot: 0, nddot: 0, perigee: 500, apogee: 510, period: 95, stale: 0,
    observed: null,
    ...over,
  };
  return FIELDS.map((f) => base[f]);
}

const raw = {
  generated: "2026-12-06T12:00:00+00:00",
  fields: FIELDS,
  objects: [
    row({ id: 25544, name: "ISS (ZARYA)", intl: "1998-067A", family: "ISS", tags: ["stations"] }),
    row({ id: 44713, name: "STARLINK-1007", family: "Starlink" }),
    row({ id: 37348, name: "USA 224", epoch: null, n: null, orbit: "", tags: ["military-name"] }),
    row({ id: 30000, name: "FENGYUN 1C DEB", type: "DEB", status: "", owner: "PRC", orbit: "LEO" }),
    row({ id: 20000, name: "SL-12 R/B", type: "R/B", status: "", owner: "CIS", orbit: "HEO" }),
    row({ id: 10000, name: "OLD BIRD", status: "-", orbit: "GEO", tags: ["military"] }),
    row({ id: 900000000, name: "Simulated analyst object", type: "SIM", status: "", owner: "", src: "simulated" }),
    row({ id: 40964, name: "USA 264", src: "gcat-shape", tags: ["military-name"] }),
  ],
  stats: {} as RawCatalog["stats"],
} satisfies RawCatalog;
const objects = parseCatalog(raw);
const byId = (id: number): SpaceObject => objects.find((o) => o.id === id)!;

describe("parseCatalog", () => {
  it("maps rows to objects and numbers them in order", () => {
    expect(objects.map((o) => o.index)).toEqual([0, 1, 2, 3, 4, 5, 6, 7]);
    expect(byId(25544).name).toBe("ISS (ZARYA)");
    expect(byId(25544).tags).toEqual(["stations"]);
  });
  it("knows which objects have no public orbit", () => {
    expect(hasOrbit(byId(25544))).toBe(true);
    expect(hasOrbit(byId(37348))).toBe(false);
  });
  it("tells real positions from invented ones", () => {
    expect(hasRealPosition(byId(25544))).toBe(true);
    expect(hasRealPosition(byId(40964))).toBe(false);       // real orbit, invented position
    expect(hasRealPosition(byId(900000000))).toBe(false);   // invented object
    expect(hasRealPosition(byId(37348))).toBe(false);       // not drawn at all
  });
});

describe("categories", () => {
  it("splits satellites by status and other objects by type", () => {
    expect(objects.map(categoryOf)).toEqual(["active", "active", "active", "debris", "rocket", "inactive", "simulated", "shape"]);
  });
  it("treats both military tags as military", () => {
    expect(objects.filter(isMilitary).map((o) => o.id)).toEqual([37348, 10000, 40964]);
  });
});

describe("filters", () => {
  const shown = (change: (f: ReturnType<typeof defaultFilters>) => void): number[] => {
    const f = defaultFilters();
    change(f);
    return objects.filter((o) => matches(o, f)).map((o) => o.id);
  };
  it("shows everything by default", () => expect(shown(() => {})).toHaveLength(8));
  it("hides simulated objects on their own switch and from every search", () => {
    expect(shown((f) => f.categories.delete("simulated"))).not.toContain(900000000);
    expect(shown((f) => { f.query = "simulated"; })).toEqual([]);
    expect(shown((f) => { f.query = "zarya"; })).toEqual([25544]);
  });
  it("hides a category", () => expect(shown((f) => f.categories.delete("debris"))).not.toContain(30000));
  it("hides an orbit class but keeps objects whose orbit is unknown", () => {
    expect(shown((f) => f.orbits.delete("LEO"))).toEqual([37348, 20000, 10000]);
    expect(shown((f) => f.categories.delete("shape"))).not.toContain(40964);
    expect(shown((f) => f.orbits.delete("GEO"))).toContain(900000000);
  });
  it("narrows to a family, an owner, or military", () => {
    expect(shown((f) => { f.family = "Starlink"; })).toEqual([44713]);
    expect(shown((f) => { f.owner = "PRC"; })).toEqual([30000]);
    expect(shown((f) => { f.militaryOnly = true; })).toEqual([37348, 10000, 40964]);
  });
});

describe("search", () => {
  it("matches part of a name in any case, or an exact number or designator", () => {
    expect(matchesQuery(byId(25544), "zarya")).toBe(true);
    expect(matchesQuery(byId(25544), "25544")).toBe(true);
    expect(matchesQuery(byId(25544), "2554")).toBe(false);
    expect(matchesQuery(byId(25544), "1998-067a")).toBe(true);
    expect(matchesQuery(byId(44713), "")).toBe(true);
  });
});

describe("helpers", () => {
  it("counts values, most common first, skipping blanks", () => {
    expect(countBy(objects, (o) => o.family)).toEqual([["ISS", 1], ["Starlink", 1]]);
    expect(countBy(objects, (o) => o.owner)[0]).toEqual(["US", 5]);
    expect(countBy(objects, (o) => o.owner).map(([owner]) => owner)).not.toContain("");
  });
  it("reads element-set epochs as UTC", () => {
    expect(ageInDays("2026-12-05T12:00:00", Date.parse("2026-12-06T12:00:00Z"))).toBeCloseTo(1, 6);
  });
});
