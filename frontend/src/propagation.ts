/** SGP4 propagation of catalogue objects to Earth-fixed coordinates. Pure code, shared by the worker and the tests. */
import { json2satrec } from "satjs/io.js";
import { gstime, propagate } from "satjs/propagation.js";
import type { SatRec } from "satjs/propagation/SatRec.js";
import { eciToEcf, eciToEcfVelocity } from "satjs/transforms.js";

/** The orbital elements the worker needs for one object. */
export interface Elements {
  id: number;
  name: string;
  intl: string;
  epoch: string;
  n: number;
  e: number;
  i: number;
  raan: number;
  argp: number;
  ma: number;
  bstar: number;
  ndot: number;
  nddot: number;
}

export interface State {
  /** Earth-fixed position, metres. */
  x: number; y: number; z: number;
  /** Velocity relative to the rotating Earth, metres per second. */
  vx: number; vy: number; vz: number;
  /** Inertial speed, kilometres per second. */
  speed: number;
}

export function makeSatrec(el: Elements): SatRec | null {
  try {
    const satrec = json2satrec({
      OBJECT_NAME: el.name,
      OBJECT_ID: el.intl,
      EPOCH: el.epoch,
      MEAN_MOTION: el.n,
      ECCENTRICITY: el.e,
      INCLINATION: el.i,
      RA_OF_ASC_NODE: el.raan,
      ARG_OF_PERICENTER: el.argp,
      MEAN_ANOMALY: el.ma,
      EPHEMERIS_TYPE: 0,
      CLASSIFICATION_TYPE: "U",
      NORAD_CAT_ID: el.id,
      ELEMENT_SET_NO: 999,
      REV_AT_EPOCH: 0,
      BSTAR: el.bstar,
      MEAN_MOTION_DOT: el.ndot,
      MEAN_MOTION_DDOT: el.nddot,
    });
    return satrec.error ? null : satrec;
  } catch {
    return null;
  }
}

/** Earth-fixed state at ``date``, or null when SGP4 reports an error (for example a decayed orbit). */
export function stateAt(satrec: SatRec, date: Date, gmst: number = gstime(date)): State | null {
  const result = propagate(satrec, date);
  if (!result || !result.position || !Number.isFinite(result.position.x)) return null;
  const p = eciToEcf(result.position, gmst);
  const v = eciToEcfVelocity(result.position, result.velocity, gmst);
  const { x: ix, y: iy, z: iz } = result.velocity;
  return {
    x: p.x * 1000, y: p.y * 1000, z: p.z * 1000,
    vx: v.x * 1000, vy: v.y * 1000, vz: v.z * 1000,
    speed: Math.hypot(ix, iy, iz),
  };
}

const MU_KM3_S2 = 398600.4418;

type Vec3 = [number, number, number];
const cross = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const norm = (a: Vec3): number => Math.hypot(a[0], a[1], a[2]);

/**
 * The orbit as a closed curve in inertial (TEME) axes, metres: x, y, z per point.
 *
 * Built from the ellipse the object is on at ``date``: its position and
 * velocity fix the orbit plane, shape and orientation, and the curve is then
 * the ellipse equation r = p / (1 + e cos v) evaluated at equal steps of the
 * angle v. That gives a smooth curve with more points where it bends most
 * (near the lowest point), which sampling by time does not. The object itself
 * lies exactly on the curve at ``date``. Empty when there is no closed orbit.
 */
export function orbitEllipse(satrec: SatRec, date: Date, samples = 360): Float64Array {
  const result = propagate(satrec, date);
  if (!result || !result.position || !Number.isFinite(result.position.x)) return new Float64Array();
  const r: Vec3 = [result.position.x, result.position.y, result.position.z];
  const v: Vec3 = [result.velocity.x, result.velocity.y, result.velocity.z];
  const h = cross(r, v);                                   // angular momentum: normal to the orbit plane
  const rLength = norm(r);
  const vxh = cross(v, h);
  // Eccentricity vector: points at the lowest point of the orbit, length = eccentricity.
  const eVector: Vec3 = [vxh[0] / MU_KM3_S2 - r[0] / rLength, vxh[1] / MU_KM3_S2 - r[1] / rLength, vxh[2] / MU_KM3_S2 - r[2] / rLength];
  const e = norm(eVector);
  if (e >= 1 || norm(h) === 0) return new Float64Array();
  const semiLatus = (norm(h) ** 2) / MU_KM3_S2;
  // A circle has no lowest point; any direction in the plane will do as the start.
  const toPerigee: Vec3 = e > 1e-8 ? [eVector[0] / e, eVector[1] / e, eVector[2] / e] : [r[0] / rLength, r[1] / rLength, r[2] / rLength];
  const hLength = norm(h);
  const alongTrack = cross([h[0] / hLength, h[1] / hLength, h[2] / hLength], toPerigee);

  const points = new Float64Array((samples + 1) * 3);
  for (let k = 0; k <= samples; k++) {
    const angle = (2 * Math.PI * k) / samples;
    const radius = (semiLatus / (1 + e * Math.cos(angle))) * 1000;
    const c = Math.cos(angle) * radius;
    const s = Math.sin(angle) * radius;
    points[k * 3] = c * toPerigee[0] + s * alongTrack[0];
    points[k * 3 + 1] = c * toPerigee[1] + s * alongTrack[1];
    points[k * 3 + 2] = c * toPerigee[2] + s * alongTrack[2];
  }
  return points;
}

/** Inertial (TEME) position at ``date`` in metres, or null. Used by the tests to compare with ``orbitEllipse``. */
export function inertialPosition(satrec: SatRec, date: Date): Vec3 | null {
  const result = propagate(satrec, date);
  if (!result || !result.position || !Number.isFinite(result.position.x)) return null;
  return [result.position.x * 1000, result.position.y * 1000, result.position.z * 1000];
}

export { gstime };
export type { SatRec };
