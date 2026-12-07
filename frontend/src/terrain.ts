/**
 * Terrain for the whole globe, poles included, from a source that needs no key.
 *
 * The elevation data (Mapzen "Terrarium" tiles hosted by AWS Open Data) is cut
 * in web-mercator tiles, which stop at 85.05 degrees latitude. A terrain
 * provider laid out the same way leaves a hole in the globe at each pole.
 * This one is laid out in plain longitude/latitude tiles, which reach the
 * poles, and fills each of its tiles by reading the mercator tiles underneath.
 */
import { Credit, CustomHeightmapTerrainProvider, GeographicTilingScheme } from "cesium";

const SOURCE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png";
const SOURCE_CREDIT = "Elevation: Mapzen Terrain Tiles on AWS (SRTM, GMTED2010, ETOPO1 and other public sources)";
const SOURCE_TILE_PX = 256;
const MAX_MERCATOR_LATITUDE = 85.0511287798;

/** Heights per side of one terrain tile. */
export const SAMPLES = 33;
/** Deepest terrain level fetched; finer levels are interpolated by Cesium. About 150 m between samples. */
const MAX_LEVEL = 12;
/** A terrain tile reads its heights from at most this many rows of source tiles (see ``sourceZoom``). */
const MAX_SOURCE_ROWS = 2;
/** Decoded source tiles kept in memory: 128 KB each. */
const CACHE_TILES = 160;

export interface Rectangle {
  west: number; south: number; east: number; north: number;
}

/** Bounds in degrees of a longitude/latitude tile: 2 x 1 tiles at level 0, y counted from the north. */
export function tileRectangle(x: number, y: number, level: number): Rectangle {
  const size = 180 / 2 ** level;
  return { west: -180 + x * size, east: -180 + (x + 1) * size, north: 90 - y * size, south: 90 - (y + 1) * size };
}

/** Position of a place in the mercator pixel grid of zoom ``z`` (x east, y south, fractional). */
export function mercatorPixel(longitude: number, latitude: number, z: number): { x: number; y: number } {
  const clamped = Math.max(-MAX_MERCATOR_LATITUDE, Math.min(MAX_MERCATOR_LATITUDE, latitude));
  const phi = (clamped * Math.PI) / 180;
  const worldPx = SOURCE_TILE_PX * 2 ** z;
  return {
    x: ((longitude + 180) / 360) * worldPx,
    y: ((1 - Math.log(Math.tan(phi) + 1 / Math.cos(phi)) / Math.PI) / 2) * worldPx,
  };
}

/**
 * Source zoom to read a terrain tile from. A longitude/latitude tile of level
 * L is as wide as a mercator tile of zoom L + 1, but towards the poles
 * mercator tiles get shorter, so one terrain tile would span many rows of
 * them. The zoom is lowered until it spans at most ``MAX_SOURCE_ROWS``.
 */
export function sourceZoom(rectangle: Rectangle, level: number): number {
  let z = level + 1;
  while (z > 0) {
    const rows = mercatorPixel(0, rectangle.south, z).y / SOURCE_TILE_PX - mercatorPixel(0, rectangle.north, z).y / SOURCE_TILE_PX;
    if (rows <= MAX_SOURCE_ROWS) break;
    z--;
  }
  return z;
}

/** Metres above sea level from one Terrarium pixel. The sea floor is flattened to sea level. */
export function decodeHeight(red: number, green: number, blue: number): number {
  return Math.max(0, red * 256 + green + blue / 256 - 32768);
}

/** Heights of one source tile, row by row from the north-west corner, or null when it cannot be had. */
type SourceTile = Int16Array | null;

const cache = new Map<string, Promise<SourceTile>>();

async function decodeSourceTile(z: number, x: number, y: number): Promise<SourceTile> {
  try {
    const reply = await fetch(SOURCE_URL.replace("{z}", String(z)).replace("{x}", String(x)).replace("{y}", String(y)));
    if (!reply.ok) return null;
    // Colour management or premultiplication would change the numbers packed into the pixels.
    const bitmap = await createImageBitmap(await reply.blob(), { premultiplyAlpha: "none", colorSpaceConversion: "none" });
    const context = new OffscreenCanvas(SOURCE_TILE_PX, SOURCE_TILE_PX).getContext("2d", { willReadFrequently: true });
    if (!context) return null;
    context.drawImage(bitmap, 0, 0);
    bitmap.close();
    const { data } = context.getImageData(0, 0, SOURCE_TILE_PX, SOURCE_TILE_PX);
    const heights = new Int16Array(SOURCE_TILE_PX * SOURCE_TILE_PX);
    for (let i = 0; i < heights.length; i++) heights[i] = decodeHeight(data[i * 4], data[i * 4 + 1], data[i * 4 + 2]);
    return heights;
  } catch {
    return null;
  }
}

function sourceTile(z: number, x: number, y: number): Promise<SourceTile> {
  const key = `${z}/${x}/${y}`;
  let tile = cache.get(key);
  if (tile) {
    cache.delete(key);                           // re-inserted below: most recently used last
  } else {
    tile = decodeSourceTile(z, x, y);
    if (cache.size >= CACHE_TILES) cache.delete(cache.keys().next().value as string);
  }
  cache.set(key, tile);
  return tile;
}

/**
 * Heights for one terrain tile, row by row from the north-west corner. Rejects
 * when a source tile cannot be had; Cesium then interpolates from the tile above.
 */
async function tileHeights(x: number, y: number, level: number): Promise<Float32Array> {
  const rectangle = tileRectangle(x, y, level);
  const z = sourceZoom(rectangle, level);
  const tilesAcross = 2 ** z;

  // Where each of the SAMPLES x SAMPLES heights sits in the source pixel grid.
  const px = new Float64Array(SAMPLES);
  const py = new Float64Array(SAMPLES);
  for (let i = 0; i < SAMPLES; i++) {
    const t = i / (SAMPLES - 1);
    const maxPixel = tilesAcross * SOURCE_TILE_PX - 1;
    px[i] = Math.min(maxPixel, Math.floor(mercatorPixel(rectangle.west + t * (rectangle.east - rectangle.west), 0, z).x));
    py[i] = Math.min(maxPixel, Math.floor(mercatorPixel(0, rectangle.north - t * (rectangle.north - rectangle.south), z).y));
  }

  const needed = new Map<string, Promise<SourceTile>>();
  for (const sx of px) {
    for (const sy of py) {
      const tx = Math.floor(sx / SOURCE_TILE_PX);
      const ty = Math.floor(sy / SOURCE_TILE_PX);
      const key = `${tx}/${ty}`;
      if (!needed.has(key)) needed.set(key, sourceTile(z, tx, ty));
    }
  }
  const loaded = new Map<string, SourceTile>();
  await Promise.all([...needed].map(async ([key, tile]) => loaded.set(key, await tile)));
  if ([...loaded.values()].some((tile) => tile === null)) {
    throw new Error(`No elevation data for terrain tile ${level}/${x}/${y}.`);
  }

  const heights = new Float32Array(SAMPLES * SAMPLES);
  for (let row = 0; row < SAMPLES; row++) {
    const ty = Math.floor(py[row] / SOURCE_TILE_PX);
    const inTileY = py[row] - ty * SOURCE_TILE_PX;
    for (let column = 0; column < SAMPLES; column++) {
      const tx = Math.floor(px[column] / SOURCE_TILE_PX);
      const tile = loaded.get(`${tx}/${ty}`)!;
      heights[row * SAMPLES + column] = tile![inTileY * SOURCE_TILE_PX + (px[column] - tx * SOURCE_TILE_PX)];
    }
  }
  return heights;
}

/** Terrain provider for the scene. Beyond 85 degrees it repeats the heights of the last source row. */
export function createTerrainProvider(): CustomHeightmapTerrainProvider {
  const provider = new CustomHeightmapTerrainProvider({
    width: SAMPLES,
    height: SAMPLES,
    tilingScheme: new GeographicTilingScheme(),
    callback: tileHeights,
    credit: new Credit(SOURCE_CREDIT),
  });
  // Tells Cesium not to ask below MAX_LEVEL at all; it interpolates finer tiles itself.
  provider.getTileDataAvailable = (_x: number, _y: number, level: number) => level <= MAX_LEVEL;
  return provider;
}
