import { describe, expect, it } from "vitest";
import { decodeHeight, mercatorPixel, sourceZoom, tileRectangle } from "./terrain";

describe("longitude/latitude tiles", () => {
  it("has two tiles at level 0 that meet at Greenwich and reach both poles", () => {
    expect(tileRectangle(0, 0, 0)).toEqual({ west: -180, east: 0, north: 90, south: -90 });
    expect(tileRectangle(1, 0, 0)).toEqual({ west: 0, east: 180, north: 90, south: -90 });
  });
  it("counts rows from the north", () => {
    expect(tileRectangle(0, 0, 1)).toMatchObject({ north: 90, south: 0 });
    expect(tileRectangle(3, 1, 1)).toMatchObject({ west: 90, east: 180, north: 0, south: -90 });
  });
});

describe("mercator pixel grid", () => {
  it("puts 0 N 0 E at the centre and the corners at the corners", () => {
    expect(mercatorPixel(0, 0, 0)).toEqual({ x: 128, y: 128 });
    expect(mercatorPixel(-180, 85.0511287798, 0).x).toBe(0);
    expect(mercatorPixel(-180, 85.0511287798, 0).y).toBeCloseTo(0, 6);
    expect(mercatorPixel(180, -85.0511287798, 2).y).toBeCloseTo(1024, 6);
  });
  it("treats everything beyond 85.05 degrees as the last row, so the poles repeat it", () => {
    expect(mercatorPixel(10, 90, 3).y).toBeCloseTo(0, 6);
    expect(mercatorPixel(10, -90, 3).y).toBeCloseTo(2048, 6);
  });
  it("matches the worked example in Google's map-tile documentation (Chicago at zoom 3)", () => {
    // World coordinate (65.67, 95.17) -> pixel (525, 761) -> tile (2, 2).
    const { x, y } = mercatorPixel(-87.65, 41.85, 3);
    expect([Math.floor(x), Math.floor(y)]).toEqual([525, 761]);
    expect([Math.floor(x / 256), Math.floor(y / 256)]).toEqual([2, 2]);
  });
});

describe("source zoom", () => {
  it("is one more than the terrain level near the equator", () => {
    expect(sourceZoom(tileRectangle(64, 31, 5), 5)).toBe(6);
  });
  it("drops towards the poles so a tile never reads more than two source rows", () => {
    for (const [y, level] of [[0, 3], [1, 5], [3, 8], [0, 10]] as const) {
      const rectangle = tileRectangle(0, y, level);
      const z = sourceZoom(rectangle, level);
      const rows = (mercatorPixel(0, rectangle.south, z).y - mercatorPixel(0, rectangle.north, z).y) / 256;
      expect(z).toBeLessThanOrEqual(level + 1);
      expect(rows).toBeLessThanOrEqual(2);
    }
  });
  it("copes with the tile that is entirely beyond the mercator limit", () => {
    expect(sourceZoom(tileRectangle(0, 0, 6), 6)).toBe(7);     // 87.2 to 90 N: zero rows, any zoom will do
  });
});

describe("Terrarium heights", () => {
  it("decodes sea level, a mountain and flattens the sea floor", () => {
    expect(decodeHeight(128, 0, 0)).toBe(0);
    expect(decodeHeight(162, 144, 0)).toBe(8848);
    expect(decodeHeight(128, 0, 128)).toBe(0.5);
    expect(decodeHeight(112, 0, 0)).toBe(0);                    // 4,096 m below sea level
  });
});
