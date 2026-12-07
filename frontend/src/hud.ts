/**
 * The status line at the bottom of the screen: frame rate, time per frame,
 * time the graphics card spends per frame, graphics memory and JavaScript memory.
 *
 * Every figure says where it comes from in the line's tooltip. Figures the
 * browser does not give out are shown as "n/a" rather than guessed.
 */
import type { Scene } from "cesium";
import { memoryInfo, type MemoryInfo } from "./gpuMemory";

const UPDATE_EVERY_MS = 1000;
/** Timer queries still waiting for the graphics card's answer. More would mean answers are not arriving. */
const MAX_PENDING_QUERIES = 6;

export interface HudFigures {
  fps: number;
  frameMs: number;
  worstFrameMs: number;
  gpuMs?: number;
  gpuMemory?: MemoryInfo;
  /** Bytes the page's JavaScript heap uses (Chromium only). */
  jsHeap?: number;
  pixelRatio: number;
  renderer: string;
}

/** Summarise one second of frames, given the milliseconds between consecutive frames. */
export function summarise(intervalsMs: number[]): Pick<HudFigures, "fps" | "frameMs" | "worstFrameMs"> {
  const intervals = intervalsMs.filter((ms) => ms > 0);
  const total = intervals.reduce((sum, ms) => sum + ms, 0);
  return {
    fps: total > 0 ? (intervals.length * 1000) / total : 0,
    frameMs: intervals.length ? total / intervals.length : 0,
    worstFrameMs: intervals.length ? Math.max(...intervals) : 0,
  };
}

export function formatBytes(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  if (bytes >= 1024 ** 2) return `${Math.round(bytes / 1024 ** 2)} MB`;
  return `${Math.round(bytes / 1024)} KB`;
}

/** The visible line. */
export function hudLine(f: HudFigures): string {
  const parts = [
    `${Math.round(f.fps)} fps`,
    `${f.frameMs.toFixed(1)} ms/frame`,
    // No "% busy": the timer can count waiting time (see hudDetails), so a percentage would overstate the load.
    f.gpuMs === undefined ? "GPU time n/a" : `GPU ${f.gpuMs.toFixed(1)} ms/frame`,
    f.gpuMemory ? `GPU memory ${formatBytes(f.gpuMemory.total)}` : "GPU memory n/a",
    f.jsHeap === undefined ? "JS memory n/a" : `JS memory ${formatBytes(f.jsHeap)}`,
  ];
  return parts.join(" · ");
}

/** The tooltip: the breakdown, and what each figure means. */
export function hudDetails(f: HudFigures): string {
  const lines = [
    `Graphics card: ${f.renderer || "not reported by the browser"}; drawing at ${f.pixelRatio}× screen resolution.`,
    `Frames: ${f.fps.toFixed(1)} per second, ${f.frameMs.toFixed(1)} ms on average, slowest ${f.worstFrameMs.toFixed(1)} ms in the last second.`,
    f.gpuMs === undefined
      ? "GPU time: this browser does not expose the graphics card's timer (EXT_disjoint_timer_query_webgl2)."
      : `GPU time: ${f.gpuMs.toFixed(2)} ms per frame by the graphics card's own timer, from the frame's first command to its last. `
        + "Useful for comparing settings; on Apple chips it also counts waiting between commands, so it can be longer than the frame itself.",
  ];
  if (f.gpuMemory) {
    const m = f.gpuMemory;
    lines.push(
      `GPU memory requested by this page: ${formatBytes(m.total)}`,
      `  textures ${formatBytes(m.textures)} (${m.counts.textures}), buffers ${formatBytes(m.buffers)} (${m.counts.buffers}),`,
      `  render buffers ${formatBytes(m.renderbuffers)} (${m.counts.renderbuffers}), screen about ${formatBytes(m.screen)}.`,
      "  Counted from the page's own requests; the driver may reserve more. On Apple chips this memory is shared with the rest of the system.",
    );
  }
  lines.push(f.jsHeap === undefined
    ? "JS memory: this browser does not report it (Chrome and Edge do)."
    : "JS memory: the page's JavaScript heap as Chrome reports it, rounded by the browser; the propagation worker is not included.");
  return lines.join("\n");
}

type TimerExtension = { TIME_ELAPSED_EXT: number; GPU_DISJOINT_EXT: number };

/**
 * Times each frame on the graphics card with a timer query, where the browser
 * offers one. A query brackets everything Cesium draws in the frame; its
 * answer arrives a few frames later.
 */
class GpuTimer {
  private readonly gl: WebGL2RenderingContext | null;
  private readonly ext: TimerExtension | null;
  private active: WebGLQuery | null = null;
  private readonly pending: WebGLQuery[] = [];
  /** Results that arrived since the last call to ``take``. */
  private results: number[] = [];

  constructor(canvas: HTMLCanvasElement) {
    this.gl = canvas.getContext("webgl2");
    this.ext = (this.gl?.getExtension("EXT_disjoint_timer_query_webgl2") as TimerExtension | null) ?? null;
  }

  get available(): boolean {
    return this.ext !== null;
  }

  begin(): void {
    const { gl, ext } = this;
    if (!gl || !ext || this.active || this.pending.length >= MAX_PENDING_QUERIES) return;
    const query = gl.createQuery();
    if (!query) return;
    gl.beginQuery(ext.TIME_ELAPSED_EXT, query);
    this.active = query;
  }

  end(): void {
    const { gl, ext } = this;
    if (!gl || !ext || !this.active) return;
    gl.endQuery(ext.TIME_ELAPSED_EXT);
    this.pending.push(this.active);
    this.active = null;
    this.collect();
  }

  private collect(): void {
    const { gl, ext } = this;
    if (!gl || !ext) return;
    // A "disjoint" event (power change, another app on the card) makes the answers in flight meaningless.
    const disjoint = gl.getParameter(ext.GPU_DISJOINT_EXT) as boolean;
    while (this.pending.length && gl.getQueryParameter(this.pending[0], gl.QUERY_RESULT_AVAILABLE)) {
      const query = this.pending.shift()!;
      if (!disjoint) this.results.push((gl.getQueryParameter(query, gl.QUERY_RESULT) as number) / 1e6);
      gl.deleteQuery(query);
    }
  }

  take(): number[] {
    const taken = this.results;
    this.results = [];
    return taken;
  }
}

interface JsMemory { usedJSHeapSize: number }

/** Start updating ``element`` once a second. ``extra`` supplies the rendering density and the card's name. */
export function startHud(scene: Scene, element: HTMLElement, extra: () => { pixelRatio: number; renderer: string }): void {
  const timer = new GpuTimer(scene.canvas);
  let intervals: number[] = [];
  let previous = 0;
  scene.preRender.addEventListener(() => timer.begin());
  scene.postRender.addEventListener(() => {
    timer.end();
    const now = performance.now();
    if (previous) intervals.push(now - previous);
    previous = now;
  });
  // Rendering stops while the tab is hidden; the gap is not a slow frame.
  document.addEventListener("visibilitychange", () => { previous = 0; });

  setInterval(() => {
    const gpuTimes = timer.take();
    const figures: HudFigures = {
      ...summarise(intervals),
      gpuMs: gpuTimes.length ? gpuTimes.reduce((sum, ms) => sum + ms, 0) / gpuTimes.length : undefined,
      gpuMemory: memoryInfo(scene.canvas.getContext("webgl2") ?? scene.canvas.getContext("webgl")),
      jsHeap: (performance as unknown as { memory?: JsMemory }).memory?.usedJSHeapSize,
      ...extra(),
    };
    intervals = [];
    element.textContent = hudLine(figures);
    element.title = hudDetails(figures);
    element.dataset.fps = figures.fps.toFixed(1);
    element.dataset.gpuMemory = String(figures.gpuMemory?.total ?? "");
    element.dataset.gpuTimer = String(timer.available);
  }, UPDATE_EVERY_MS);
}
