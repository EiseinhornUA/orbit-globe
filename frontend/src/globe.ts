/** The Cesium scene: lit Earth, map layers, one point per object, selection and orbit line. */
import {
  Cartesian2, Cartesian3, Cartographic, Color, ImageryLayer, JulianDate, LabelCollection, LabelStyle,
  Math as CesiumMath, Matrix3, Matrix4, PointPrimitiveCollection, PolylineCollection, Material,
  PostProcessStageLibrary, SceneTransforms, ScreenSpaceEventHandler, ScreenSpaceEventType,
  Simon1994PlanetaryPositions, TileMapServiceImageryProvider, Transforms, UrlTemplateImageryProvider, Viewer,
  buildModuleUrl, type Label, type PointPrimitive, type Polyline,
} from "cesium";
import { CATEGORIES, categoryOf, hasOrbit, type Category, type SpaceObject } from "./catalog";
import { installCelestial } from "./celestial";
import { installMemoryTracking } from "./gpuMemory";
import { GpuPoints, type PointLook } from "./gpuPoints";
import { createTerrainProvider } from "./terrain";

const STRIDE = 6;
/** Linear extrapolation between worker passes is only trusted this far, seconds. */
const MAX_EXTRAPOLATION_S = 120;
/**
 * Camera heights, metres, between which night gives way to a fully lit map.
 * Above the upper one the night side is dark with city lights; below the lower
 * one the ground is lit whatever the hour, so street-level imagery stays
 * usable. The band sits low enough for the sharpest city-light tiles to be seen.
 */
const NIGHT_FADE_NEAR = 2.5e5;
const NIGHT_FADE_FAR = 6e5;
/** A click selects the nearest object within this many CSS pixels. */
const PICK_RADIUS_PX = 9;
const EARTH_SHADOW_RADIUS_M = 6.371e6;
/** How much of its brightness a point keeps while it is in the Earth's shadow. */
const SHADOW_ALPHA = 0.3;
/** The Sun's direction is recomputed once per this many frames; it moves slowly. */
const SUN_EVERY_FRAMES = 20;
/** Size and opacity of the points by distance: larger when the camera is close, small and fainter
 *  from afar so 50,000 points do not hide the Earth. Distances in metres. */
const POINT_LOOK: PointLook = {
  shadowAlpha: SHADOW_ALPHA, shadowRadius: EARTH_SHADOW_RADIUS_M,
  scaleNear: 1.5e6, scaleAtNear: 1.7, scaleFar: 4e7, scaleAtFar: 0.32,
  fadeNear: 3e6, fadeFar: 5e7, fadeAtFar: 0.6,
};
/** Sizes in CSS pixels. Debris and simulated stand-ins are drawn smaller and fainter than satellites. */
const POINT_SIZE: Partial<Record<Category, number>> = { debris: 2.5, shape: 2.5, simulated: 2 };
const POINT_ALPHA: Partial<Record<Category, number>> = { debris: 0.75, shape: 0.7, simulated: 0.5 };
const SELECTED_SIZE = 9;
/** Drawn as a soft-edged glowing line, so it needs more width than a hard one. */
const ORBIT_WIDTH = 6;
/**
 * Above this camera height the view is fixed to the stars and the Earth turns
 * beneath it, as it does in space. Below it the camera stays over the same
 * ground, as a map does; otherwise the ground would slide away at up to 465 m/s.
 */
const STAR_FIXED_ABOVE_M = 1.2e6;
/**
 * Rendering density, in drawn pixels per CSS pixel, best first. The scene
 * starts at the screen's own density and steps down this list while the frame
 * rate stays under ``MIN_FPS``: a 5-megapixel retina canvas is too much for
 * some graphics cards.
 */
const PIXEL_RATIO_STEPS = [2, 1.5, 1.25, 1];
const MIN_FPS = 28;
const FPS_WINDOW_MS = 3000;
/** Frame rate is not judged while the first tiles are still loading. */
const FPS_WARMUP_MS = 6000;

export type BaseLayerKey = "esri" | "sentinel" | "bluemarble";

const BASE_LAYERS: Record<BaseLayerKey, { url: string; maximumLevel: number; credit: string }> = {
  esri: {
    url: "https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    maximumLevel: 19,
    credit: "Imagery: Esri, Maxar, Earthstar Geographics, and the GIS User Community",
  },
  sentinel: {
    url: "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2024_3857/default/g/{z}/{y}/{x}.jpg",
    maximumLevel: 15,
    credit: "Sentinel-2 cloudless 2024 by EOX (contains modified Copernicus Sentinel data)",
  },
  bluemarble: {
    url: "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/BlueMarble_ShadedRelief_Bathymetry/default/2004-08-01/GoogleMapsCompatible_Level8/{z}/{y}/{x}.jpeg",
    maximumLevel: 8,
    credit: "Blue Marble: NASA Earth Observatory / GIBS",
  },
};

const NIGHT_LIGHTS = {
  url: "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_Black_Marble/default/2016-01-01/GoogleMapsCompatible_Level8/{z}/{y}/{x}.png",
  maximumLevel: 8,
  credit: "Night lights: NASA Black Marble / GIBS",
};

/**
 * Tiles baked on the server leave out empty areas (open ocean, clear sky), so
 * a "not found" is expected there and Cesium shows the coarser tile above it.
 * Listening to the error event keeps those from being printed as errors.
 */
function quietProvider(url: string, maximumLevel: number, credit: string): UrlTemplateImageryProvider {
  const provider = new UrlTemplateImageryProvider({ url, maximumLevel, credit });
  provider.errorEvent.addEventListener(() => {});
  return provider;
}

const scratchMatrix = new Matrix3();
const scratchRotation = new Matrix3();
const scratchDelta = new Matrix3();
const scratchViewProjection = new Matrix4();

export interface Performance {
  /** Drawn pixels per CSS pixel. */
  pixelRatio: number;
  /** Graphics card as the browser reports it, or "" when it does not say. */
  renderer: string;
}

export interface LiveState {
  latitude: number;
  longitude: number;
  altitudeKm: number;
  speedKmS: number;
  inShadow: boolean;
}

export class Globe {
  readonly viewer: Viewer;
  /** Every object, drawn and moved on the graphics card. Created once the catalogue is known. */
  private points: GpuPoints | undefined;
  /** Four colour bytes per object, kept for the selection marker. */
  private colors: Uint8Array = new Uint8Array();
  /** The one enlarged, outlined point that marks the selected object. */
  private readonly marker: PointPrimitive;
  private readonly sunDirection = new Cartesian3(1, 0, 0);
  private frame = 0;
  /** Inertial-to-Earth-fixed rotation at the previous frame; undefined right after a jump in time. */
  private previousEarthRotation: Matrix3 | undefined;
  private flying = false;
  /** Object to fly to as soon as fresh positions arrive, or -1. */
  private pendingFlight = -1;
  /**
   * Drawn pixels per CSS pixel. Cesium scales point sizes and line widths by
   * this itself; labels and the pick window are not scaled, so they are here.
   */
  private pixelRatio = 1;
  private selectedName = "";
  private fpsWindowStart = performance.now() + FPS_WARMUP_MS;
  private fpsFrames = 0;
  private slowWindows = 0;
  private readonly orbitLines: PolylineCollection;
  private readonly labels: LabelCollection;
  private orbitLine: Polyline | undefined;
  private label: Label | undefined;
  private baseLayer: ImageryLayer | undefined;
  private nightLayer: ImageryLayer | undefined;
  private overlayLayers = new Map<string, ImageryLayer>();
  private nightEnabled = true;
  private states: Float32Array = new Float32Array();
  private statesTime = 0;
  private selected = -1;
  private selectedSpeed = NaN;
  private readonly scratch = new Cartesian3();

  /** Called with the catalogue index of a clicked object, or -1 for empty space. */
  onPick: (index: number) => void = () => {};

  constructor(container: HTMLElement) {
    installMemoryTracking();                 // must precede the WebGL context the viewer creates
    this.viewer = new Viewer(container, {
      baseLayer: false,
      baseLayerPicker: false,
      geocoder: false,
      homeButton: false,
      sceneModePicker: false,
      navigationHelpButton: false,
      animation: false,
      timeline: false,
      fullscreenButton: false,
      infoBox: false,
      selectionIndicator: false,
      shouldAnimate: true,
      useBrowserRecommendedResolution: false,
      // On laptops with two graphics cards, ask for the fast one.
      contextOptions: { webgl: { powerPreference: "high-performance" } },
    });

    const { scene, clock } = this.viewer;
    clock.currentTime = JulianDate.now();
    clock.multiplier = 1;
    scene.globe.enableLighting = true;
    scene.globe.baseColor = Color.fromCssColorString("#0b1a2b");
    this.applyLook();
    installCelestial(this.viewer);
    // Real relief when the camera is near the ground; covers the poles (see terrain.ts).
    this.viewer.terrainProvider = createTerrainProvider();
    // Night gives way to a lit map as the camera comes down (see NIGHT_FADE_*).
    scene.globe.lightingFadeOutDistance = NIGHT_FADE_NEAR;
    scene.globe.lightingFadeInDistance = NIGHT_FADE_FAR;
    scene.globe.nightFadeOutDistance = NIGHT_FADE_NEAR;
    scene.globe.nightFadeInDistance = NIGHT_FADE_FAR;
    scene.screenSpaceCameraController.minimumZoomDistance = 150;
    scene.screenSpaceCameraController.maximumZoomDistance = 4e8;
    this.viewer.camera.setView({ destination: Cartesian3.fromDegrees(-0.38, 30, 2.6e7) });

    // Low-resolution whole-Earth picture shipped with Cesium: fills the poles,
    // which web-mercator map tiles do not cover, and shows before tiles load.
    scene.imageryLayers.add(ImageryLayer.fromProviderAsync(
      TileMapServiceImageryProvider.fromUrl(buildModuleUrl("Assets/Textures/NaturalEarthII")), {}));
    this.setBaseLayer("esri");
    this.nightLayer = scene.imageryLayers.addImageryProvider(new UrlTemplateImageryProvider(NIGHT_LIGHTS));
    this.nightLayer.dayAlpha = 0;
    this.nightLayer.brightness = 2.2;

    this.marker = (scene.primitives.add(new PointPrimitiveCollection()) as PointPrimitiveCollection).add({
      position: Cartesian3.ZERO, pixelSize: SELECTED_SIZE, outlineColor: Color.WHITE, outlineWidth: 2, show: false,
    });
    this.orbitLines = scene.primitives.add(new PolylineCollection());
    this.labels = scene.primitives.add(new LabelCollection());

    const screenRatio = window.devicePixelRatio || 1;
    this.setPixelRatio(PIXEL_RATIO_STEPS.find((step) => step <= screenRatio) ?? 1);
    scene.preUpdate.addEventListener(() => this.updateFrame());
    // A hidden tab is throttled by the browser, which says nothing about the
    // graphics card: start measuring afresh once the tab is visible again.
    document.addEventListener("visibilitychange", () => {
      this.fpsWindowStart = performance.now() + FPS_WARMUP_MS;
      this.fpsFrames = 0;
      this.slowWindows = 0;
    });
    new ScreenSpaceEventHandler(scene.canvas).setInputAction((click: { position: Cartesian2 }) => {
      this.onPick(this.nearestObject(click.position.x, click.position.y));
    }, ScreenSpaceEventType.LEFT_CLICK);
  }

  /**
   * Catalogue index of the drawn object nearest a canvas position (CSS pixels),
   * or -1 when none is within reach. Done here rather than by the graphics
   * card: one pass over the positions is quick and happens only on a click.
   */
  private nearestObject(x: number, y: number): number {
    const { scene } = this.viewer;
    const { camera, canvas } = scene;
    const m = Matrix4.multiply(camera.frustum.projectionMatrix, camera.viewMatrix, scratchViewProjection);
    const halfWidth = canvas.clientWidth / 2;
    const halfHeight = canvas.clientHeight / 2;
    const p = this.scratch;
    let best = -1;
    let bestDistanceSq = PICK_RADIUS_PX * PICK_RADIUS_PX;
    for (let i = 0; i < this.visible.length; i++) {
      if (!this.visible[i] || !this.positionOf(i, p)) continue;
      const w = m[3] * p.x + m[7] * p.y + m[11] * p.z + m[15];
      if (w <= 0) continue;                                     // behind the camera
      const dx = (1 + (m[0] * p.x + m[4] * p.y + m[8] * p.z + m[12]) / w) * halfWidth - x;
      const dy = (1 - (m[1] * p.x + m[5] * p.y + m[9] * p.z + m[13]) / w) * halfHeight - y;
      const distanceSq = dx * dx + dy * dy;
      if (distanceSq < bestDistanceSq && !this.behindEarth(p, camera.positionWC)) {
        best = i;
        bestDistanceSq = distanceSq;
      }
    }
    return best;
  }

  /** Rendering density and graphics card, for the status line. */
  performance(): Performance {
    if (this.renderer === undefined) {
      const gl = this.viewer.scene.canvas.getContext("webgl2") ?? this.viewer.scene.canvas.getContext("webgl");
      const info = gl?.getExtension("WEBGL_debug_renderer_info");
      this.renderer = gl && info ? String(gl.getParameter(info.UNMASKED_RENDERER_WEBGL)) : "";
    }
    return { pixelRatio: this.pixelRatio, renderer: this.renderer };
  }
  private renderer: string | undefined;

  /** Change the rendering density and redraw the selection label to match. */
  private setPixelRatio(ratio: number): void {
    this.pixelRatio = ratio;
    this.viewer.resolutionScale = ratio / (window.devicePixelRatio || 1);
    // Dense pixels need less anti-aliasing, and it is the costliest part at high density.
    this.viewer.scene.msaaSamples = ratio > 1.25 ? 2 : 4;
    this.styleSelection();
  }

  /** Step the rendering density down when two measuring windows in a row are too slow. */
  private watchFrameRate(): void {
    const now = performance.now();
    const elapsed = now - this.fpsWindowStart;
    if (elapsed < 0) return;                 // still warming up, or just back from a hidden tab
    this.fpsFrames++;
    if (elapsed < FPS_WINDOW_MS) return;
    const fps = (this.fpsFrames * 1000) / elapsed;
    this.fpsWindowStart = now;
    this.fpsFrames = 0;
    this.slowWindows = fps < MIN_FPS ? this.slowWindows + 1 : 0;
    const next = PIXEL_RATIO_STEPS[PIXEL_RATIO_STEPS.indexOf(this.pixelRatio) + 1];
    if (this.slowWindows >= 2 && next !== undefined) {
      this.slowWindows = 0;
      this.setPixelRatio(next);
    }
  }

  /** Atmosphere, glare and tone mapping: the parts that make the Earth look lit rather than textured. */
  private applyLook(): void {
    const { scene } = this.viewer;
    // HDR and bloom were tried and rejected: they blew out deserts and turned
    // 35,000 small points into a glowing shell that hid the Earth.
    scene.globe.showGroundAtmosphere = true;
    scene.globe.atmosphereLightIntensity = 11;
    if (scene.skyAtmosphere) scene.skyAtmosphere.atmosphereLightIntensity = 52;
    if (scene.sun) scene.sun.glowFactor = 1.4;
    const flare = scene.postProcessStages.add(PostProcessStageLibrary.createLensFlareStage());
    flare.uniforms.intensity = 1.6;
    flare.uniforms.distortion = 10;
    flare.uniforms.ghostDispersal = 0.4;
    flare.uniforms.haloWidth = 0.4;
    flare.uniforms.dirtAmount = 0.3;
    flare.uniforms.earthRadius = 6378137;
  }

  /** Unit vector from the Earth's centre to the Sun, in Earth-fixed axes, at the scene's time. */
  private updateSunDirection(): void {
    const time = this.viewer.clock.currentTime;
    const toFixed = Transforms.computeIcrfToFixedMatrix(time, scratchMatrix)
      ?? Transforms.computeTemeToPseudoFixedMatrix(time, scratchMatrix);
    const sun = Simon1994PlanetaryPositions.computeSunPositionInEarthInertialFrame(time, this.sunDirection);
    Matrix3.multiplyByVector(toFixed, sun, sun);
    Cartesian3.normalize(sun, sun);
  }

  /** True when a position is inside the cylinder of shadow behind the Earth. */
  private isShadowed(p: Cartesian3): boolean {
    const along = Cartesian3.dot(p, this.sunDirection);
    if (along >= 0) return false;
    return Cartesian3.magnitudeSquared(p) - along * along < EARTH_SHADOW_RADIUS_M * EARTH_SHADOW_RADIUS_M;
  }

  /** Simulation time, milliseconds since the Unix epoch. */
  now(): number {
    return JulianDate.toDate(this.viewer.clock.currentTime).getTime();
  }

  setSpeed(multiplier: number): void {
    this.viewer.clock.multiplier = multiplier;
    this.viewer.clock.shouldAnimate = multiplier !== 0;
  }

  /** Jump the simulation to a moment given in milliseconds since the Unix epoch. */
  setTime(ms: number): void {
    this.viewer.clock.currentTime = JulianDate.fromDate(new Date(ms));
    // A jump is not the Earth turning: keep the camera over the same ground.
    this.previousEarthRotation = undefined;
  }

  setBaseLayer(key: BaseLayerKey): void {
    const layers = this.viewer.scene.imageryLayers;
    if (this.baseLayer) layers.remove(this.baseLayer);
    this.baseLayer = layers.addImageryProvider(new UrlTemplateImageryProvider(BASE_LAYERS[key]), 1);
  }

  setSunLighting(on: boolean): void {
    this.viewer.scene.globe.enableLighting = on;
  }

  setNightLights(on: boolean): void {
    this.nightEnabled = on;
  }

  /** Replace the night-lights source, for example with tiles baked on the server. */
  setNightSource(url: string, maximumLevel: number, credit: string): void {
    const layers = this.viewer.scene.imageryLayers;
    const index = this.nightLayer ? layers.indexOf(this.nightLayer) : layers.length;
    if (this.nightLayer) layers.remove(this.nightLayer);
    this.nightLayer = layers.addImageryProvider(quietProvider(url, maximumLevel, credit), index);
    this.nightLayer.dayAlpha = 0;
    this.nightLayer.brightness = 2.2;
  }

  /** Show or hide a named overlay served as XYZ tiles (for example clouds). */
  setOverlay(name: string, on: boolean, url: string, maximumLevel: number, credit: string, alpha = 1): void {
    const layers = this.viewer.scene.imageryLayers;
    const held = this.overlayLayers.get(name);
    if (held) {
      held.show = on;
    } else if (on) {
      const layer = layers.addImageryProvider(quietProvider(url, maximumLevel, credit));
      layer.alpha = alpha;
      this.overlayLayers.set(name, layer);
    }
  }

  /** One point per object. Objects without an orbit get a slot too, so indices line up; they are never drawn. */
  setObjects(objects: SpaceObject[]): void {
    const palette = new Map(CATEGORIES.map((c) => [c.key, Color.fromCssColorString(c.color)]));
    this.colors = new Uint8Array(objects.length * 4);
    const sizes = new Float32Array(objects.length);
    for (const o of objects) {
      if (!hasOrbit(o)) continue;
      const category = categoryOf(o);
      const color = palette.get(category)!;
      this.colors.set([
        Color.floatToByte(color.red), Color.floatToByte(color.green), Color.floatToByte(color.blue),
        Color.floatToByte(POINT_ALPHA[category] ?? 0.95),
      ], o.index * 4);
      sizes[o.index] = POINT_SIZE[category] ?? 3.5;
    }
    const { scene } = this.viewer;
    if (this.points) scene.primitives.remove(this.points);
    this.points = scene.primitives.add(new GpuPoints(scene, objects.length, this.colors, sizes, POINT_LOOK)) as GpuPoints;
    this.visible = new Uint8Array(objects.length);
  }

  /** Positions and velocities from the worker for simulation time ``time``. */
  applyStates(time: number, states: Float32Array, selected: number, selectedSpeed: number): void {
    this.states = states;
    this.statesTime = time;
    this.points?.setStates(states);
    if (selected === this.selected) this.selectedSpeed = selectedSpeed;
    if (this.pendingFlight >= 0) {
      const index = this.pendingFlight;
      this.pendingFlight = -1;
      this.flyTo(index);
    }
  }

  /** ``visible[i]`` is 1 when object ``i`` passes the filters. */
  setVisible(visible: Uint8Array): void {
    this.visible = visible;
    this.points?.setVisible(visible);
  }
  private visible: Uint8Array = new Uint8Array();

  select(index: number, name = ""): void {
    this.selected = index;
    this.selectedName = name;
    this.selectedSpeed = NaN;
    this.setOrbit(new Float64Array());
    this.styleSelection();
  }

  /** Mark and label the selected object at the current rendering density. */
  private styleSelection(): void {
    const px = this.pixelRatio;
    this.labels.removeAll();
    this.label = undefined;
    this.marker.show = false;
    if (this.selected < 0 || this.selected * 4 >= this.colors.length) return;
    const [red, green, blue] = this.colors.subarray(this.selected * 4, this.selected * 4 + 3);
    this.marker.color = Color.fromBytes(red, green, blue, 255);
    this.label = this.labels.add({
      position: Cartesian3.ZERO,
      show: false,
      text: this.selectedName,
      font: `600 ${Math.round(14 * px)}px 'IBM Plex Sans', sans-serif`,
      fillColor: Color.WHITE,
      outlineColor: Color.BLACK,
      outlineWidth: 3 * px,
      style: LabelStyle.FILL_AND_OUTLINE,
      pixelOffset: new Cartesian2(12 * px, -12 * px),
    });
  }

  /**
   * Draw the orbit of the selected object from points in inertial axes (x, y, z
   * per sample, metres). The line is turned into Earth-fixed axes by the
   * collection's model matrix, updated every frame, so it stays put among the
   * stars while the Earth turns inside it.
   */
  setOrbit(points: Float64Array): void {
    if (points.length < 6) {
      if (this.orbitLine) this.orbitLine.show = false;
      return;
    }
    const positions = Cartesian3.unpackArray(Array.from(points));
    if (!this.orbitLine) {
      this.orbitLine = this.orbitLines.add({
        positions,
        width: ORBIT_WIDTH,
        material: Material.fromType("PolylineGlow", { color: Color.WHITE.withAlpha(0.9), glowPower: 0.22, taperPower: 1 }),
      });
    } else {
      this.orbitLine.positions = positions;
      this.orbitLine.show = true;
    }
  }

  /** Indices of objects the last propagation pass could not place (orbit data too old, or decayed). */
  unplaceable(candidates: Iterable<number>): Set<number> {
    const failed = new Set<number>();
    for (const index of candidates) {
      if (Number.isNaN(this.states[index * STRIDE] ?? NaN)) failed.add(index);
    }
    return failed;
  }

  /** Current Earth-fixed position of an object, or undefined before it has one. */
  positionOf(index: number, result = new Cartesian3()): Cartesian3 | undefined {
    const base = index * STRIDE;
    const s = this.states;
    if (base + 5 >= s.length || Number.isNaN(s[base])) return undefined;
    const dt = CesiumMath.clamp((this.now() - this.statesTime) / 1000, -MAX_EXTRAPOLATION_S, MAX_EXTRAPOLATION_S);
    result.x = s[base] + s[base + 3] * dt;
    result.y = s[base + 1] + s[base + 4] * dt;
    result.z = s[base + 2] + s[base + 5] * dt;
    return result;
  }

  liveState(index: number): LiveState | undefined {
    const position = this.positionOf(index);
    if (!position) return undefined;
    const carto = Cartographic.fromCartesian(position);
    return {
      latitude: CesiumMath.toDegrees(carto.latitude),
      longitude: CesiumMath.toDegrees(carto.longitude),
      altitudeKm: carto.height / 1000,
      speedKmS: this.selectedSpeed,
      inShadow: this.isShadowed(position),
    };
  }

  /** Put the camera above a place; straight down unless a heading and pitch (degrees) are given. */
  lookAt(longitude: number, latitude: number, heightMetres: number, headingDeg = 0, pitchDeg = -90): void {
    this.viewer.camera.setView({
      destination: Cartesian3.fromDegrees(longitude, latitude, heightMetres),
      orientation: { heading: CesiumMath.toRadians(headingDeg), pitch: CesiumMath.toRadians(pitchDeg), roll: 0 },
    });
  }

  flyTo(index: number): void {
    // Right after a jump in time the stored positions are from before the jump:
    // wait for the next propagation pass rather than fly to where the object was.
    if (Math.abs(this.now() - this.statesTime) / 1000 > MAX_EXTRAPOLATION_S) {
      this.pendingFlight = index;
      return;
    }
    const position = this.positionOf(index);
    if (!position) return;
    const distance = Cartesian3.magnitude(position);
    const viewHeight = Math.max(2.5e6, (distance - 6.371e6) * 1.2);
    this.flying = true;
    const landed = (): void => { this.flying = false; };
    this.viewer.camera.flyTo({
      destination: Cartesian3.multiplyByScalar(position, (distance + viewHeight) / distance, new Cartesian3()),
      duration: 1.5,
      complete: landed,
      cancel: landed,
    });
  }

  /** Canvas pixel of an object if it is on screen and not behind the Earth. Used by the end-to-end tests. */
  screenPosition(index: number): { x: number; y: number } | undefined {
    const position = this.positionOf(index);
    if (!position) return undefined;
    const { scene } = this.viewer;
    const occluded = this.behindEarth(position, scene.camera.positionWC);
    const pixel = SceneTransforms.worldToWindowCoordinates(scene, position);
    return pixel && !occluded ? { x: pixel.x, y: pixel.y } : undefined;
  }

  private behindEarth(position: Cartesian3, camera: Cartesian3): boolean {
    // Closest approach of the camera-to-object segment to the Earth's centre.
    const ray = Cartesian3.subtract(position, camera, new Cartesian3());
    const t = CesiumMath.clamp(-Cartesian3.dot(camera, ray) / Cartesian3.dot(ray, ray), 0, 1);
    const closest = Cartesian3.add(camera, Cartesian3.multiplyByScalar(ray, t, ray), ray);
    return Cartesian3.magnitude(closest) < 6.36e6;
  }

  /**
   * Keep the camera still among the stars while the Earth turns: move it, in
   * Earth-fixed axes, by the rotation the Earth made since the last frame.
   */
  private followStars(earthRotation: Matrix3): void {
    const { camera } = this.viewer;
    const previous = this.previousEarthRotation;
    if (previous && !this.flying && camera.positionCartographic.height > STAR_FIXED_ABOVE_M) {
      const delta = Matrix3.multiply(earthRotation, Matrix3.transpose(previous, scratchDelta), scratchDelta);
      for (const vector of [camera.position, camera.direction, camera.up, camera.right]) {
        Matrix3.multiplyByVector(delta, vector, vector);
      }
    }
    this.previousEarthRotation = Matrix3.clone(earthRotation, previous ?? new Matrix3());
  }

  /** Per-frame work. Nothing here loops over the objects: their motion happens in the vertex shader. */
  private updateFrame(): void {
    this.watchFrameRate();
    const earthRotation = Transforms.computeTemeToPseudoFixedMatrix(this.viewer.clock.currentTime, scratchRotation);
    this.followStars(earthRotation);
    this.orbitLines.modelMatrix = Matrix4.fromRotation(earthRotation, this.orbitLines.modelMatrix);
    if (this.frame++ % SUN_EVERY_FRAMES === 0) {
      this.updateSunDirection();
      if (this.points) Cartesian3.clone(this.sunDirection, this.points.sunDirection);
    }
    if (this.points) {
      this.points.secondsSincePass = CesiumMath.clamp(
        (this.now() - this.statesTime) / 1000, -MAX_EXTRAPOLATION_S, MAX_EXTRAPOLATION_S);
    }
    const selectedPosition = this.selected >= 0 ? this.positionOf(this.selected, this.scratch) : undefined;
    this.marker.show = Boolean(selectedPosition);
    if (selectedPosition) this.marker.position = selectedPosition;
    if (this.label) {
      if (selectedPosition) this.label.position = selectedPosition;
      this.label.show = Boolean(selectedPosition);
    }
    if (this.nightLayer) {
      const height = this.viewer.camera.positionCartographic.height;
      const fade = CesiumMath.clamp((height - NIGHT_FADE_NEAR) / (NIGHT_FADE_FAR - NIGHT_FADE_NEAR), 0, 1);
      const lit = this.nightEnabled && this.viewer.scene.globe.enableLighting;
      this.nightLayer.nightAlpha = lit ? fade : 0;
      this.nightLayer.show = lit && fade > 0;
    }
  }
}
