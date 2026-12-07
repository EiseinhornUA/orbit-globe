import { describe, expect, it } from "vitest";
import reference from "./fixtures/sgp4-reference.json";
import { inertialPosition, makeSatrec, orbitEllipse, stateAt, type Elements } from "./propagation";

/** OMM record as CelesTrak serves it -> the fields the worker receives. */
function toElements(r: Record<string, string | number>): Elements {
  return {
    id: Number(r.NORAD_CAT_ID), name: String(r.OBJECT_NAME), intl: String(r.OBJECT_ID), epoch: String(r.EPOCH),
    n: Number(r.MEAN_MOTION), e: Number(r.ECCENTRICITY), i: Number(r.INCLINATION), raan: Number(r.RA_OF_ASC_NODE),
    argp: Number(r.ARG_OF_PERICENTER), ma: Number(r.MEAN_ANOMALY), bstar: Number(r.BSTAR),
    ndot: Number(r.MEAN_MOTION_DOT), nddot: Number(r.MEAN_MOTION_DDOT),
  };
}

// Reference values come from tests/make_sgp4_reference.py (Python sgp4 + astropy), not from this code.
describe(`positions agree with ${reference.generated_with}`, () => {
  for (const testCase of reference.cases) {
    it(`${testCase.note}: within 1 km at every sample`, () => {
      const satrec = makeSatrec(toElements(testCase.elements));
      expect(satrec).not.toBeNull();
      for (const sample of testCase.samples) {
        const state = stateAt(satrec!, new Date(sample.time));
        expect(state).not.toBeNull();
        const [x, y, z] = sample.ecef_km;
        const errorKm = Math.hypot(state!.x / 1000 - x, state!.y / 1000 - y, state!.z / 1000 - z);
        expect(errorKm, `${sample.time}`).toBeLessThan(1);
        expect(state!.speed).toBeCloseTo(sample.speed_km_s, 3);
      }
    });
  }
});

describe("orbit ellipse", () => {
  const radiusKm = (track: Float64Array, i: number): number => Math.hypot(track[i * 3], track[i * 3 + 1], track[i * 3 + 2]) / 1000;

  for (const testCase of reference.cases) {
    const satrec = makeSatrec(toElements(testCase.elements))!;
    const start = new Date(testCase.samples[0].time);

    it(`${testCase.note}: closed, and the object is on it now and for the rest of the revolution`, () => {
      const track = orbitEllipse(satrec, start, 720);
      expect(track.length).toBe(721 * 3);
      expect(Math.hypot(track[0] - track[2160], track[1] - track[2161], track[2] - track[2162])).toBeLessThan(1e-3);

      const periodMinutes = 1440 / Number(testCase.elements.MEAN_MOTION);
      // The frozen ellipse ignores the slow drift the Earth's bulge causes, so allow a little more later on.
      for (const [fraction, toleranceKm] of [[0, 0.5], [0.25, 60], [0.5, 60], [0.75, 60]] as const) {
        const at = inertialPosition(satrec, new Date(start.getTime() + fraction * periodMinutes * 60_000))!;
        let nearestKm = Infinity;
        for (let i = 0; i <= 720; i++) {
          nearestKm = Math.min(nearestKm, Math.hypot(track[i * 3] - at[0], track[i * 3 + 1] - at[1], track[i * 3 + 2] - at[2]) / 1000);
        }
        // Neighbouring points of the curve are up to a few hundred km apart on the largest orbits.
        const spacingKm = (2 * Math.PI * radiusKm(track, 360)) / 720;
        expect(nearestKm, `at ${fraction} of a revolution`).toBeLessThan(toleranceKm + spacingKm);
      }
    });
  }

  it("spans the lowest and highest points of an elongated orbit", () => {
    const heo = reference.cases.find((c) => Number(c.elements.ECCENTRICITY) > 0.6)!;
    const track = orbitEllipse(makeSatrec(toElements(heo.elements))!, new Date(heo.samples[0].time));
    const radii = Array.from({ length: 361 }, (_, i) => radiusKm(track, i));
    expect(radii[0]).toBe(Math.min(...radii));              // the curve starts at the lowest point
    expect(Math.max(...radii) / Math.min(...radii)).toBeGreaterThan(4);
  });
});

describe("bad input", () => {
  it("returns null for elements SGP4 cannot use", () => {
    const broken = { ...toElements(reference.cases[0].elements), e: 1.5 };
    const satrec = makeSatrec(broken);
    expect(satrec === null || stateAt(satrec, new Date()) === null).toBe(true);
  });
});
