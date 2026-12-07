import { describe, expect, it } from "vitest";
import { formatBytes, hudDetails, hudLine, summarise, type HudFigures } from "./hud";

describe("frame summary", () => {
  it("turns frame gaps into frames per second, average and worst", () => {
    const s = summarise([16, 17, 16, 17, 50]);
    expect(s.fps).toBeCloseTo((5 * 1000) / 116, 6);
    expect(s.frameMs).toBeCloseTo(23.2, 6);
    expect(s.worstFrameMs).toBe(50);
  });
  it("reports zeros when nothing was drawn", () => {
    expect(summarise([])).toEqual({ fps: 0, frameMs: 0, worstFrameMs: 0 });
  });
});

describe("byte sizes", () => {
  it("uses KB, MB and GB in steps of 1024", () => {
    expect(formatBytes(512 * 1024)).toBe("512 KB");
    expect(formatBytes(830 * 1024 ** 2)).toBe("830 MB");
    expect(formatBytes(1.5 * 1024 ** 3)).toBe("1.50 GB");
  });
});

const base: HudFigures = { fps: 59.6, frameMs: 16.8, worstFrameMs: 33.1, pixelRatio: 1.5, renderer: "Apple M2" };

describe("status line", () => {
  it("shows every figure when the browser gives them out", () => {
    const line = hudLine({
      ...base, gpuMs: 4.2, jsHeap: 412 * 1024 ** 2,
      gpuMemory: { textures: 600 * 1024 ** 2, buffers: 200 * 1024 ** 2, renderbuffers: 0, screen: 30 * 1024 ** 2,
                   total: 830 * 1024 ** 2, counts: { textures: 900, buffers: 1200, renderbuffers: 2 } },
    });
    expect(line).toBe("60 fps · 16.8 ms/frame · GPU 4.2 ms/frame · GPU memory 830 MB · JS memory 412 MB");
  });
  it("says n/a instead of guessing", () => {
    expect(hudLine(base)).toBe("60 fps · 16.8 ms/frame · GPU time n/a · GPU memory n/a · JS memory n/a");
    expect(hudDetails(base)).toContain("does not expose the graphics card's timer");
    expect(hudDetails(base)).toContain("does not report it");
  });
  it("names the graphics card and the rendering density in the tooltip", () => {
    expect(hudDetails(base)).toContain("Apple M2");
    expect(hudDetails(base)).toContain("1.5× screen resolution");
  });
});
