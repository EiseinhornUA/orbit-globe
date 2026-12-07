/**
 * The celestial backdrop: NASA's Deep Star Maps 2020 as the sky box, and the
 * planets as small labelled points at their true places among the stars.
 *
 * The cube faces in public/skybox are made by tools/make_skybox.py; see
 * public/skybox/README.md for their source, licence and orientation.
 */
import {
  Cartesian2, Cartesian3, Color, Credit, HorizontalOrigin, IntersectionTests, JulianDate, LabelCollection, LabelStyle,
  Matrix3, PointPrimitiveCollection, Ray, Resource, SceneMode, SkyBox, Transforms, VerticalOrigin,
  type Label, type PointPrimitive, type Scene, type Viewer,
} from "cesium";

// ---------------------------------------------------------------------------
// Planet positions (no Cesium, so that they can be tested on their own)
// ---------------------------------------------------------------------------

export const PLANET_NAMES = ["Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune"] as const;
export type PlanetName = (typeof PLANET_NAMES)[number];

/** Where a planet is as seen from the centre of the Earth, in the J2000 equatorial frame. */
export interface PlanetDirection {
  name: PlanetName;
  /** Right ascension, degrees, 0 to 360. */
  ra: number;
  /** Declination, degrees, -90 to 90. */
  dec: number;
  /** Distance from the centre of the Earth, astronomical units. */
  distanceAu: number;
  /** The same direction as a unit vector: x to the equinox, z to the north celestial pole. */
  unit: [number, number, number];
}

/** A value at J2000 and its change per Julian century. */
type Element = readonly [atEpoch: number, perCentury: number];

interface Orbit {
  /** Semi-major axis, astronomical units. */
  a: Element;
  /** Eccentricity. */
  e: Element;
  /** Inclination to the J2000 ecliptic, degrees. */
  inclination: Element;
  /** Mean longitude, degrees. */
  meanLongitude: Element;
  /** Longitude of perihelion, degrees. */
  perihelion: Element;
  /** Longitude of the ascending node, degrees. */
  node: Element;
}

/**
 * Keplerian elements from JPL, "Approximate Positions of the Planets", table 1
 * (https://ssd.jpl.nasa.gov/planets/approx_pos.html), copied as published.
 * JPL gives them as valid for 1800 to 2050. Checked against the JPL DE440s
 * ephemeris at 400 random dates from 1900 to 2049, the directions they give
 * from the Earth were within 0.21 degrees for every planet (worst: Saturn;
 * the inner planets within 0.06). Outside 1800 to 2050 they degrade slowly
 * rather than fail.
 */
const ORBITS: Record<PlanetName, Orbit> = {
  Mercury: {
    a: [0.38709927, 0.00000037], e: [0.20563593, 0.00001906], inclination: [7.00497902, -0.00594749],
    meanLongitude: [252.2503235, 149472.67411175], perihelion: [77.45779628, 0.16047689], node: [48.33076593, -0.12534081],
  },
  Venus: {
    a: [0.72333566, 0.0000039], e: [0.00677672, -0.00004107], inclination: [3.39467605, -0.0007889],
    meanLongitude: [181.9790995, 58517.81538729], perihelion: [131.60246718, 0.00268329], node: [76.67984255, -0.27769418],
  },
  Mars: {
    a: [1.52371034, 0.00001847], e: [0.0933941, 0.00007882], inclination: [1.84969142, -0.00813131],
    meanLongitude: [-4.55343205, 19140.30268499], perihelion: [-23.94362959, 0.44441088], node: [49.55953891, -0.29257343],
  },
  Jupiter: {
    a: [5.202887, -0.00011607], e: [0.04838624, -0.00013253], inclination: [1.30439695, -0.00183714],
    meanLongitude: [34.39644051, 3034.74612775], perihelion: [14.72847983, 0.21252668], node: [100.47390909, 0.20469106],
  },
  Saturn: {
    a: [9.53667594, -0.0012506], e: [0.05386179, -0.00050991], inclination: [2.48599187, 0.00193609],
    meanLongitude: [49.95424423, 1222.49362201], perihelion: [92.59887831, -0.41897216], node: [113.66242448, -0.28867794],
  },
  Uranus: {
    a: [19.18916464, -0.00196176], e: [0.04725744, -0.00004397], inclination: [0.77263783, -0.00242939],
    meanLongitude: [313.23810451, 428.48202785], perihelion: [170.9542763, 0.40805281], node: [74.01692503, 0.04240589],
  },
  Neptune: {
    a: [30.06992276, 0.00026291], e: [0.00859048, 0.00005105], inclination: [1.77004347, 0.00035372],
    meanLongitude: [-55.12002969, 218.45945325], perihelion: [44.96476227, -0.32241464], node: [131.78422574, -0.00508664],
  },
};

/**
 * The Earth-Moon barycentre from the same table. It stands in for the Earth:
 * the two are at most 4,700 km apart, under 0.01 degrees as seen from Venus.
 */
const EARTH_ORBIT: Orbit = {
  a: [1.00000261, 0.00000562], e: [0.01671123, -0.00004392], inclination: [-0.00001531, -0.01294668],
  meanLongitude: [100.46457166, 35999.37244981], perihelion: [102.93768193, 0.32327364], node: [0, 0],
};

const RADIANS = Math.PI / 180;
/** 2000-01-01 12:00, the epoch of the elements, in milliseconds since the Unix epoch. */
const J2000_UNIX_MS = Date.UTC(2000, 0, 1, 12);
const MS_PER_JULIAN_CENTURY = 36525 * 86_400_000;
/** Tilt of the J2000 equator to the J2000 ecliptic, the value JPL gives with the elements. */
const OBLIQUITY = 23.43928 * RADIANS;
const KEPLER_TOLERANCE = 1e-10;
/** Newton's method needs 4 steps at Mercury's eccentricity; this only bounds the loop. */
const KEPLER_MAX_STEPS = 12;

/**
 * Julian centuries since J2000. The elements are defined on Terrestrial Time,
 * which runs 69 s ahead of UTC; that is ignored, because in 69 s no planet
 * moves more than 0.002 degrees across the sky.
 */
function centuriesSinceJ2000(date: Date): number {
  return (date.getTime() - J2000_UNIX_MS) / MS_PER_JULIAN_CENTURY;
}

/** Position relative to the Sun in the J2000 ecliptic frame, astronomical units. */
function heliocentricPosition(orbit: Orbit, centuries: number): [number, number, number] {
  const at = (element: Element): number => element[0] + element[1] * centuries;
  const a = at(orbit.a);
  const e = at(orbit.e);
  const inclination = at(orbit.inclination) * RADIANS;
  const node = at(orbit.node) * RADIANS;
  const perihelionArgument = at(orbit.perihelion) * RADIANS - node;
  const meanAnomaly = (at(orbit.meanLongitude) - at(orbit.perihelion)) * RADIANS;

  // Kepler's equation, E - e sin E = M, solved for the eccentric anomaly E.
  let eccentricAnomaly = meanAnomaly + e * Math.sin(meanAnomaly);
  for (let step = 0; step < KEPLER_MAX_STEPS; step++) {
    const correction = (eccentricAnomaly - e * Math.sin(eccentricAnomaly) - meanAnomaly)
      / (1 - e * Math.cos(eccentricAnomaly));
    eccentricAnomaly -= correction;
    if (Math.abs(correction) < KEPLER_TOLERANCE) break;
  }

  // In the plane of the orbit, x towards perihelion.
  const x = a * (Math.cos(eccentricAnomaly) - e);
  const y = a * Math.sqrt(1 - e * e) * Math.sin(eccentricAnomaly);
  const cosW = Math.cos(perihelionArgument), sinW = Math.sin(perihelionArgument);
  const cosN = Math.cos(node), sinN = Math.sin(node);
  const cosI = Math.cos(inclination), sinI = Math.sin(inclination);
  return [
    (cosW * cosN - sinW * sinN * cosI) * x + (-sinW * cosN - cosW * sinN * cosI) * y,
    (cosW * sinN + sinW * cosN * cosI) * x + (-sinW * sinN + cosW * cosN * cosI) * y,
    sinW * sinI * x + cosW * sinI * y,
  ];
}

/**
 * The seven planets as seen from the centre of the Earth at `date`: the
 * planet's position minus the Earth's, turned from the ecliptic to the J2000
 * equator. These are geometric directions; light-travel time and aberration
 * are left out (under 0.02 degrees together).
 */
export function planetDirections(date: Date): PlanetDirection[] {
  const centuries = centuriesSinceJ2000(date);
  const earth = heliocentricPosition(EARTH_ORBIT, centuries);
  const cosTilt = Math.cos(OBLIQUITY), sinTilt = Math.sin(OBLIQUITY);
  return PLANET_NAMES.map((name) => {
    const planet = heliocentricPosition(ORBITS[name], centuries);
    const eclipticY = planet[1] - earth[1];
    const eclipticZ = planet[2] - earth[2];
    const x = planet[0] - earth[0];
    const y = cosTilt * eclipticY - sinTilt * eclipticZ;
    const z = sinTilt * eclipticY + cosTilt * eclipticZ;
    const distanceAu = Math.hypot(x, y, z);
    return {
      name,
      ra: ((Math.atan2(y, x) / RADIANS) + 360) % 360,
      dec: Math.asin(z / distanceAu) / RADIANS,
      distanceAu,
      unit: [x / distanceAu, y / distanceAu, z / distanceAu],
    };
  });
}

/**
 * Rotation from the J2000 equatorial frame to the mean equator and equinox of
 * `date`, as 9 numbers row by row. IAU 1976 precession angles (Lieske 1979),
 * the same formula tools/make_skybox.py uses to turn the star map.
 */
export function precessionFromJ2000(date: Date): number[] {
  const t = centuriesSinceJ2000(date);
  const arcseconds = RADIANS / 3600;
  const zeta = (2306.2181 * t + 0.30188 * t * t + 0.017998 * t * t * t) * arcseconds;
  const z = (2306.2181 * t + 1.09468 * t * t + 0.018203 * t * t * t) * arcseconds;
  const theta = (2004.3109 * t - 0.42665 * t * t - 0.041833 * t * t * t) * arcseconds;
  const cosZeta = Math.cos(zeta), sinZeta = Math.sin(zeta);
  const cosZ = Math.cos(z), sinZ = Math.sin(z);
  const cosTheta = Math.cos(theta), sinTheta = Math.sin(theta);
  return [
    cosZ * cosTheta * cosZeta - sinZ * sinZeta, -cosZ * cosTheta * sinZeta - sinZ * cosZeta, -cosZ * sinTheta,
    sinZ * cosTheta * cosZeta + cosZ * sinZeta, -sinZ * cosTheta * sinZeta + cosZ * cosZeta, -sinZ * sinTheta,
    sinTheta * cosZeta, -sinTheta * sinZeta, cosTheta,
  ];
}

// ---------------------------------------------------------------------------
// Star map
// ---------------------------------------------------------------------------

/** Cesium's name for each cube face, and the file that holds it. */
const SKYBOX_FACES = {
  positiveX: "px", negativeX: "mx", positiveY: "py", negativeY: "my", positiveZ: "pz", negativeZ: "mz",
} as const;

/**
 * The options Cesium itself uses when it loads sky box faces from URLs
 * (Renderer/loadCubeMap.js). Using the same ones keeps the faces the same way
 * up as Cesium's default stars, which is what tools/make_skybox.py --verify
 * compares them with.
 */
const CUBE_FACE_DECODING = { flipY: true, preferImageBitmap: true };

/**
 * Share of the star map's brightness that is kept. At full strength the Milky
 * Way competes with the satellite points, which are the subject of the view.
 */
const STAR_MAP_BRIGHTNESS = 0.45;

/** A copy of a decoded cube face with every pixel scaled by ``brightness`` (0 to 1). */
async function dimmed(image: ImageBitmap | HTMLImageElement, brightness: number): Promise<ImageBitmap> {
  const canvas = document.createElement("canvas");
  canvas.width = image.width;
  canvas.height = image.height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("no 2D canvas to dim the star map with");
  context.drawImage(image, 0, 0);
  // Black laid over the picture at this opacity multiplies every pixel by ``brightness``.
  context.globalAlpha = 1 - brightness;
  context.fillStyle = "#000";
  context.fillRect(0, 0, canvas.width, canvas.height);
  // Back to the type the faces arrived as, so the sky box treats it the same way.
  return createImageBitmap(canvas);
}

/** The acknowledgement NASA asks for on the source page; listed with the app's other data credits. */
const STAR_MAP_CREDIT = "Star map: NASA/Goddard Space Flight Center Scientific Visualization Studio. Gaia DR2: ESA/Gaia/DPAC";

/**
 * Swap Cesium's default stars for the star map. The six pictures are fetched
 * first and handed to the sky box as decoded images: given URLs instead, a
 * failed download would surface as an exception inside Cesium's render loop
 * and stop the whole scene. Rejects, leaving the default stars, if any face
 * is missing, is not the same square size as the others, or is too large for
 * the graphics card (Cesium would throw on those in its render loop too).
 */
async function loadStarMap(viewer: Viewer): Promise<void> {
  const { scene } = viewer;
  const faces = Object.entries(SKYBOX_FACES);
  const images = await Promise.all(faces.map(async ([, file]) => {
    const url = `${import.meta.env.BASE_URL}skybox/${file}.jpg`;
    const image = new Resource({ url }).fetchImage(CUBE_FACE_DECODING);
    if (!image) throw new Error(`${url} was not requested`);
    return dimmed(await image, STAR_MAP_BRIGHTNESS);
  }));
  if (scene.isDestroyed()) return;
  const size = images[0].width;
  if (images.some((image) => image.width !== size || image.height !== size)) {
    throw new Error("the six faces are not squares of one size");
  }
  if (size > scene.maximumCubeMapSize) {
    throw new Error(`${size} px faces exceed this device's limit of ${scene.maximumCubeMapSize} px`);
  }
  // A new SkyBox, not new sources on the default one: if the default faces
  // were still downloading, they would replace the star map when they arrive.
  const defaultStars = scene.skyBox;
  scene.skyBox = new SkyBox({ sources: Object.fromEntries(faces.map(([face], i) => [face, images[i]])) });
  defaultStars?.destroy();
  viewer.creditDisplay.addStaticCredit(new Credit(STAR_MAP_CREDIT));
}

// ---------------------------------------------------------------------------
// Planets in the scene
// ---------------------------------------------------------------------------

const AU_METRES = 149_597_870_700;

/**
 * How far from the camera a planet is drawn, as a share of the camera's far
 * clipping distance (10 million km in Cesium 1.148 unless the app changes it).
 *
 * The planets are 38 million to 4.7 billion km away, beyond the far clipping
 * plane, so they cannot be drawn where they are. Instead each is drawn on the
 * true line of sight from the camera to the planet. That puts it at the right
 * place among the stars from any camera position, with exactly the planet's
 * real parallax and no more. The distance along that line then only has to
 * (a) be inside the far plane, so that the planet is never clipped, and
 * (b) be beyond the far side of the Earth and the Moon even from the most
 * distant camera the app allows (400,000 km up), so that the ordinary depth
 * test hides a planet behind the Earth and keeps it behind every satellite.
 * Tying it to the far plane keeps both true if the app moves that plane.
 */
const DRAW_DISTANCE_SHARE_OF_FAR_PLANE = 0.95;

/** Disc diameters in CSS pixels, larger for the planets that are brighter in the real sky. */
const DISC_SIZE: Record<PlanetName, number> = {
  Mercury: 5, Venus: 7, Mars: 6, Jupiter: 7, Saturn: 6, Uranus: 4.5, Neptune: 4.5,
};
/**
 * One warm white for every planet, with a soft ring around the disc. The
 * satellites use saturated flat colours and no ring, so a planet reads as a
 * different kind of thing at a glance.
 */
const DISC_COLOR = Color.fromCssColorString("#fff3d6");
const RING_COLOR = Color.fromCssColorString("#ffd9a0");
const RING_ALPHA = 0.3;
const RING_WIDTH = 2;
const LABEL_FONT = "12px 'IBM Plex Sans', sans-serif";
const LABEL_COLOR = Color.fromCssColorString("#e6dcc3");
const LABEL_ALPHA = 0.8;
const LABEL_OUTLINE_ALPHA = 0.55;
const LABEL_OUTLINE_WIDTH = 2;
/** Gap between the centre of the disc and the start of the label, CSS pixels. */
const LABEL_OFFSET = 10;

/** The part of Cesium's per-frame state that a primitive's update() is given and that is read here. */
interface FrameState {
  passes: { pick: boolean };
}
/** Cesium primitives all have update(), but its type declarations leave it out. */
interface Updatable {
  update(frameState: FrameState): void;
}

interface DrawnPlanet {
  name: PlanetName;
  point: PointPrimitive;
  /** Undefined until the label font has loaded. */
  label: Label | undefined;
}

/**
 * The planets as one Cesium primitive. It wraps a point collection and a
 * label collection so that it can leave them out of pick passes: a planet
 * under the pointer must never be returned by scene.pick in place of the
 * satellite the user clicked.
 */
class PlanetLayer {
  private readonly points = new PointPrimitiveCollection();
  private readonly labels = new LabelCollection();
  private readonly planets: DrawnPlanet[];
  private readonly stopListening: () => void;
  private destroyed = false;

  private readonly toFixed = new Matrix3();
  private readonly teme = new Matrix3();
  private readonly precession = new Matrix3();
  private readonly lineOfSight = new Ray();
  private readonly position = new Cartesian3();

  constructor(private readonly viewer: Viewer) {
    this.planets = PLANET_NAMES.map((name) => ({
      name,
      point: this.points.add({
        pixelSize: DISC_SIZE[name],
        color: DISC_COLOR,
        outlineColor: Color.fromAlpha(RING_COLOR, RING_ALPHA),
        outlineWidth: RING_WIDTH,
        show: false,
      }),
      label: undefined,
    }));
    this.stopListening = viewer.scene.preRender.addEventListener(
      (_scene: Scene, time: JulianDate) => this.place(time));
    // Cesium draws label glyphs once, with whatever font the browser has at
    // that moment, so the labels wait for the web font (or for it to fail).
    const addLabels = (): void => {
      if (!this.destroyed) for (const planet of this.planets) planet.label = this.addLabel(planet.name);
    };
    document.fonts.load(LABEL_FONT).then(addLabels, addLabels);
  }

  private addLabel(name: PlanetName): Label {
    const label = this.labels.add({
      position: Cartesian3.ZERO,
      text: name,
      font: LABEL_FONT,
      style: LabelStyle.FILL_AND_OUTLINE,
      fillColor: Color.fromAlpha(LABEL_COLOR, LABEL_ALPHA),
      outlineColor: Color.fromAlpha(Color.BLACK, LABEL_OUTLINE_ALPHA),
      outlineWidth: LABEL_OUTLINE_WIDTH,
      horizontalOrigin: HorizontalOrigin.LEFT,
      verticalOrigin: VerticalOrigin.CENTER,
      show: false,
    });
    this.scaleLabel(label, this.pixelRatio());
    return label;
  }

  /** Size a label, whose font and offset are in drawn pixels, for the given pixel ratio. */
  private scaleLabel(label: Label, pixelRatio: number): void {
    label.scale = pixelRatio;
    label.pixelOffset = new Cartesian2(LABEL_OFFSET * pixelRatio, 0);
  }

  /** Called by Cesium for every pass of every frame. */
  update(frameState: FrameState): void {
    if (frameState.passes.pick) return;
    (this.points as unknown as Updatable).update(frameState);
    (this.labels as unknown as Updatable).update(frameState);
  }

  /**
   * Rotation from the J2000 equatorial frame to Cesium's Earth-fixed frame.
   * Cesium's own matrix needs precession-nutation data that it downloads when
   * first asked, so for the first frames, and for dates the data does not
   * cover, the rotation is built from precession and Earth rotation alone.
   * The two agree to about 0.01 degrees, so nothing jumps when the data arrives.
   */
  private inertialToFixed(time: JulianDate): Matrix3 {
    if (Transforms.computeIcrfToFixedMatrix(time, this.toFixed)) return this.toFixed;
    Transforms.computeTemeToPseudoFixedMatrix(time, this.teme);
    Matrix3.fromRowMajorArray(precessionFromJ2000(JulianDate.toDate(time)), this.precession);
    return Matrix3.multiply(this.teme, this.precession, this.toFixed);
  }

  /** Drawn pixels per CSS pixel. Cesium scales point sizes by this itself, but not labels. */
  private pixelRatio(): number {
    return this.viewer.resolutionScale * (this.viewer.useBrowserRecommendedResolution ? 1 : window.devicePixelRatio);
  }

  /**
   * Put every planet on the camera's line of sight to it, and hide those the
   * Earth is in front of. The depth test alone would already hide the disc,
   * but not the part of its label that sticks out past the edge of the Earth.
   */
  private place(time: JulianDate): void {
    const { scene } = this.viewer;
    const inThreeD = scene.mode === SceneMode.SCENE3D;
    this.points.show = inThreeD;
    this.labels.show = inThreeD;
    if (!inThreeD) return;

    const pixelRatio = this.pixelRatio();
    const toFixed = this.inertialToFixed(time);
    const camera = scene.camera.positionWC;
    const drawDistance = scene.camera.frustum.far * DRAW_DISTANCE_SHARE_OF_FAR_PLANE;
    const directions = planetDirections(JulianDate.toDate(time));
    const sight = this.lineOfSight;
    Cartesian3.clone(camera, sight.origin);

    for (let i = 0; i < this.planets.length; i++) {
      const planet = this.planets[i];
      const { unit, distanceAu } = directions[i];
      // Where the planet really is, Earth-fixed, then the direction to it from the camera.
      Cartesian3.fromElements(unit[0], unit[1], unit[2], sight.direction);
      Cartesian3.multiplyByScalar(sight.direction, distanceAu * AU_METRES, sight.direction);
      Matrix3.multiplyByVector(toFixed, sight.direction, sight.direction);
      Cartesian3.subtract(sight.direction, camera, sight.direction);
      Cartesian3.normalize(sight.direction, sight.direction);
      const position = Ray.getPoint(sight, drawDistance, this.position);

      const visible = IntersectionTests.rayEllipsoid(sight, scene.ellipsoid) === undefined;
      planet.point.show = visible;
      planet.point.position = position;
      const { label } = planet;
      if (!label) continue;
      label.show = visible;
      label.position = position;
      // The app lowers its pixel ratio on slow graphics cards while running.
      if (label.scale !== pixelRatio) this.scaleLabel(label, pixelRatio);
    }
  }

  isDestroyed(): boolean {
    return this.destroyed;
  }

  /** Called by Cesium when the scene is destroyed. */
  destroy(): void {
    this.destroyed = true;
    this.stopListening();
    this.points.destroy();
    this.labels.destroy();
  }
}

/** Replace the default stars with the high-resolution star map and add the planets. */
export function installCelestial(viewer: Viewer): void {
  loadStarMap(viewer).catch((error: unknown) => {
    console.warn("Star map not loaded; keeping Cesium's default stars.", error);
  });
  viewer.scene.primitives.add(new PlanetLayer(viewer));
}
