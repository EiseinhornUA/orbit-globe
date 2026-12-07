/**
 * How much graphics memory this page has asked for: textures, vertex and
 * index buffers, render buffers and the screen itself.
 *
 * Browsers do not report graphics memory, so the WebGL calls that allocate or
 * free it are watched and the sizes added up. The figures are what the page
 * requested, not what the driver actually reserved: drivers pad and align, and
 * some keep copies. Accounting never throws; an unknown format counts as four
 * bytes per pixel, and an error inside the accounting is ignored so drawing
 * carries on.
 *
 * ``installMemoryTracking`` must run before the WebGL context is created.
 */

export interface MemoryInfo {
  textures: number;
  buffers: number;
  renderbuffers: number;
  /** Estimate for the screen's own colour and depth buffers. */
  screen: number;
  total: number;
  counts: { textures: number; buffers: number; renderbuffers: number };
}

// WebGL constants, written out so the accounting needs nothing from a live context.
const TEXTURE0 = 0x84c0;
const TEXTURE_CUBE_MAP = 0x8513;
const CUBE_FACE_FIRST = 0x8515;
const CUBE_FACE_LAST = 0x851a;
const ELEMENT_ARRAY_BUFFER = 0x8893;

/** Bytes per pixel of sized internal formats. */
const SIZED_FORMAT_BYTES: Record<number, number> = {
  0x8229: 1, 0x822b: 2, 0x8051: 3, 0x8058: 4, 0x8c43: 4, 0x8c41: 3,          // R8 RG8 RGB8 RGBA8 SRGB8_ALPHA8 SRGB8
  0x8056: 2, 0x8d62: 2, 0x8057: 2,                                           // RGBA4 RGB565 RGB5_A1
  0x822d: 2, 0x822f: 4, 0x881b: 6, 0x881a: 8,                                // R16F RG16F RGB16F RGBA16F
  0x822e: 4, 0x8230: 8, 0x8815: 12, 0x8814: 16,                              // R32F RG32F RGB32F RGBA32F
  0x8c3a: 4, 0x8c3d: 4, 0x8059: 4,                                           // R11F_G11F_B10F RGB9_E5 RGB10_A2
  0x81a5: 2, 0x81a6: 4, 0x8cac: 4, 0x88f0: 4, 0x8cad: 8, 0x8d48: 1,          // depth and stencil formats
  0x84f9: 4,                                                                 // DEPTH_STENCIL (render buffers)
};
/** Channels in unsized formats. */
const FORMAT_CHANNELS: Record<number, number> = {
  0x1906: 1, 0x1907: 3, 0x1908: 4, 0x1909: 1, 0x190a: 2, 0x1902: 1, 0x84f9: 1, // ALPHA RGB RGBA LUMINANCE L_A DEPTH D_S
  0x1903: 1, 0x8227: 2, 0x8d94: 1, 0x8228: 2, 0x8d98: 3, 0x8d99: 4,          // RED RG and the *_INTEGER forms
};
/** Bytes per channel of plain types. */
const TYPE_BYTES: Record<number, number> = {
  0x1400: 1, 0x1401: 1, 0x1402: 2, 0x1403: 2, 0x1404: 4, 0x1405: 4, 0x1406: 4, 0x140b: 2, 0x8d61: 2,
};
/** Bytes per pixel of packed types, whatever the format. */
const PACKED_TYPE_BYTES: Record<number, number> = {
  0x8363: 2, 0x8033: 2, 0x8034: 2, 0x84fa: 4, 0x8368: 4, 0x8c3b: 4, 0x8c3e: 4, 0x8dad: 8,
};
const UNKNOWN_BYTES_PER_PIXEL = 4;

/** Bytes per pixel for an internal format, with the format and type of the upload when there is one. */
export function bytesPerPixel(internalFormat: number, format?: number, type?: number): number {
  if (type !== undefined && PACKED_TYPE_BYTES[type] !== undefined) return PACKED_TYPE_BYTES[type];
  if (SIZED_FORMAT_BYTES[internalFormat] !== undefined) return SIZED_FORMAT_BYTES[internalFormat];
  const channels = FORMAT_CHANNELS[format ?? internalFormat];
  const size = type === undefined ? 1 : TYPE_BYTES[type];
  return channels !== undefined && size !== undefined ? channels * size : UNKNOWN_BYTES_PER_PIXEL;
}

/** Width and height of anything texImage2D accepts as a picture. */
function sourceSize(source: unknown): [number, number] {
  const s = source as Record<string, number> | null;
  if (!s) return [0, 0];
  return [s.videoWidth || s.naturalWidth || s.displayWidth || s.width || 0,
          s.videoHeight || s.naturalHeight || s.displayHeight || s.height || 0];
}

function bufferSize(data: unknown, srcOffset?: number, length?: number): number {
  if (typeof data === "number") return data;
  if (data instanceof ArrayBuffer) return data.byteLength;
  if (ArrayBuffer.isView(data)) {
    const elementBytes = (data as unknown as { BYTES_PER_ELEMENT?: number }).BYTES_PER_ELEMENT ?? 1;
    if (length) return length * elementBytes;
    return data.byteLength - (srcOffset ?? 0) * elementBytes;
  }
  return 0;
}

/** Bytes of a mip chain of ``levels`` levels starting at w x h x depth. ``shrinkDepth`` is true for 3D textures. */
function mipChainBytes(levels: number, w: number, h: number, depth: number, bpp: number, shrinkDepth: boolean): number {
  let total = 0;
  for (let level = 0; level < levels; level++) {
    total += Math.max(1, w >> level) * Math.max(1, h >> level) * (shrinkDepth ? Math.max(1, depth >> level) : depth) * bpp;
  }
  return total;
}

type GL = WebGL2RenderingContext;
type Method = (...args: never[]) => unknown;

/** Watches one context. Exposed for the tests; the app uses ``installMemoryTracking``. */
export class MemoryTracker {
  private readonly textureParts = new Map<WebGLTexture, Map<string, number>>();
  private readonly bufferBytes = new Map<WebGLBuffer, number>();
  private readonly renderbufferBytes = new Map<WebGLRenderbuffer, number>();
  private activeUnit = 0;
  /** unit -> binding point (TEXTURE_2D, TEXTURE_CUBE_MAP, ...) -> texture */
  private readonly textureBindings = new Map<number, Map<number, WebGLTexture | null>>();
  private readonly bufferBindings = new Map<number, WebGLBuffer | null>();
  /** The element buffer is part of the vertex array's state, so it is remembered per vertex array. */
  private readonly elementBufferOf = new Map<WebGLVertexArrayObject | null, WebGLBuffer | null>();
  private currentVertexArray: WebGLVertexArrayObject | null = null;
  private boundRenderbuffer: WebGLRenderbuffer | null = null;

  constructor(private readonly gl: GL) {
    this.wrap();
  }

  info(): MemoryInfo {
    const sum = (values: Iterable<number>): number => { let t = 0; for (const v of values) t += v; return t; };
    let textures = 0;
    for (const parts of this.textureParts.values()) textures += sum(parts.values());
    const buffers = sum(this.bufferBytes.values());
    const renderbuffers = sum(this.renderbufferBytes.values());
    const screen = this.screenBytes();
    return {
      textures, buffers, renderbuffers, screen, total: textures + buffers + renderbuffers + screen,
      counts: { textures: this.textureParts.size, buffers: this.bufferBytes.size, renderbuffers: this.renderbufferBytes.size },
    };
  }

  private screenBytes(): number {
    const { gl } = this;
    const pixels = (gl.drawingBufferWidth || 0) * (gl.drawingBufferHeight || 0);
    const attributes = gl.getContextAttributes?.() ?? null;
    const depth = attributes?.depth || attributes?.stencil ? 4 : 0;
    // Front and back colour buffers, plus depth/stencil; a multisampled screen keeps about four samples of each.
    const resolved = pixels * (4 * 2 + depth);
    return attributes?.antialias ? resolved + pixels * (4 + depth) * 4 : resolved;
  }

  private boundTexture(target: number): WebGLTexture | null | undefined {
    const binding = target >= CUBE_FACE_FIRST && target <= CUBE_FACE_LAST ? TEXTURE_CUBE_MAP : target;
    return this.textureBindings.get(this.activeUnit)?.get(binding);
  }

  private setTexturePart(target: number, key: string, bytes: number): void {
    const texture = this.boundTexture(target);
    if (!texture) return;
    let parts = this.textureParts.get(texture);
    if (!parts) this.textureParts.set(texture, (parts = new Map()));
    parts.set(`${target}:${key}`, bytes);
  }

  private boundBuffer(target: number): WebGLBuffer | null | undefined {
    return target === ELEMENT_ARRAY_BUFFER ? this.elementBufferOf.get(this.currentVertexArray) : this.bufferBindings.get(target);
  }

  /** Replace a method on the context with one that calls the original, then does the accounting. */
  private after(name: keyof GL, account: (args: never[], result: unknown) => void): void {
    const gl = this.gl as unknown as Record<string, Method>;
    const original = gl[name as string];
    if (typeof original !== "function") return;
    gl[name as string] = function (this: unknown, ...args: never[]) {
      const result = original.apply(this, args);
      try {
        account(args, result);
      } catch {
        // A wrong figure is better than a broken scene.
      }
      return result;
    } as Method;
  }

  private wrap(): void {
    const a = this.after.bind(this);

    // Textures
    a("activeTexture", ([unit]) => { this.activeUnit = (unit as number) - TEXTURE0; });
    a("bindTexture", ([target, texture]) => {
      let unit = this.textureBindings.get(this.activeUnit);
      if (!unit) this.textureBindings.set(this.activeUnit, (unit = new Map()));
      unit.set(target as number, texture as WebGLTexture | null);
    });
    a("createTexture", (_, texture) => { if (texture) this.textureParts.set(texture as WebGLTexture, new Map()); });
    a("deleteTexture", ([texture]) => { this.textureParts.delete(texture as WebGLTexture); });
    a("texImage2D", (args) => {
      const [target, level, internalFormat] = args as unknown as number[];
      let w: number, h: number, format: number, type: number;
      if (args.length === 6) {
        [w, h] = sourceSize(args[5]);
        format = args[3] as number;
        type = args[4] as number;
      } else {
        [w, h, , format, type] = (args as unknown as number[]).slice(3, 8);
      }
      this.setTexturePart(target, `level${level}`, w * h * bytesPerPixel(internalFormat, format, type));
    });
    a("texImage3D", (args) => {
      const [target, level, internalFormat, w, h, depth, , format, type] = args as unknown as number[];
      this.setTexturePart(target, `level${level}`, w * h * depth * bytesPerPixel(internalFormat, format, type));
    });
    a("compressedTexImage2D", (args) => {
      const [target, level] = args as unknown as number[];
      const data = args[6] as unknown;
      this.setTexturePart(target, `level${level}`, typeof data === "number" ? data : bufferSize(data));
    });
    a("copyTexImage2D", (args) => {
      const [target, level, internalFormat, , , w, h] = args as unknown as number[];
      this.setTexturePart(target, `level${level}`, w * h * bytesPerPixel(internalFormat, internalFormat, 0x1401));
    });
    a("texStorage2D", (args) => {
      const [target, levels, internalFormat, w, h] = args as unknown as number[];
      const faces = target === TEXTURE_CUBE_MAP ? 6 : 1;
      this.setTexturePart(target, "storage", faces * mipChainBytes(levels, w, h, 1, bytesPerPixel(internalFormat), false));
    });
    a("texStorage3D", (args) => {
      const [target, levels, internalFormat, w, h, depth] = args as unknown as number[];
      const is3D = target === 0x806f;
      this.setTexturePart(target, "storage", mipChainBytes(levels, w, h, depth, bytesPerPixel(internalFormat), is3D));
    });
    a("generateMipmap", ([target]) => {
      // A full mip chain adds about a third to the base picture.
      const texture = this.boundTexture(target as number);
      const parts = texture ? this.textureParts.get(texture) : undefined;
      if (!parts) return;
      let base = 0;
      for (const [key, bytes] of parts) if (key.endsWith(":level0")) base += bytes;
      parts.set(`${target}:mipmaps`, Math.round(base / 3));
    });

    // Buffers
    a("bindBuffer", ([target, buffer]) => {
      if (target === ELEMENT_ARRAY_BUFFER) this.elementBufferOf.set(this.currentVertexArray, buffer as WebGLBuffer | null);
      else this.bufferBindings.set(target as number, buffer as WebGLBuffer | null);
    });
    a("bindBufferBase", ([target, , buffer]) => { this.bufferBindings.set(target as number, buffer as WebGLBuffer | null); });
    a("bindBufferRange", ([target, , buffer]) => { this.bufferBindings.set(target as number, buffer as WebGLBuffer | null); });
    a("bindVertexArray", ([vertexArray]) => { this.currentVertexArray = vertexArray as WebGLVertexArrayObject | null; });
    a("deleteVertexArray", ([vertexArray]) => { this.elementBufferOf.delete(vertexArray as WebGLVertexArrayObject); });
    a("createBuffer", (_, buffer) => { if (buffer) this.bufferBytes.set(buffer as WebGLBuffer, 0); });
    a("deleteBuffer", ([buffer]) => { this.bufferBytes.delete(buffer as WebGLBuffer); });
    a("bufferData", (args) => {
      const buffer = this.boundBuffer(args[0] as number);
      if (buffer) this.bufferBytes.set(buffer, bufferSize(args[1], args[3] as number | undefined, args[4] as number | undefined));
    });

    // Render buffers
    a("bindRenderbuffer", ([, renderbuffer]) => { this.boundRenderbuffer = renderbuffer as WebGLRenderbuffer | null; });
    a("createRenderbuffer", (_, renderbuffer) => { if (renderbuffer) this.renderbufferBytes.set(renderbuffer as WebGLRenderbuffer, 0); });
    a("deleteRenderbuffer", ([renderbuffer]) => { this.renderbufferBytes.delete(renderbuffer as WebGLRenderbuffer); });
    a("renderbufferStorage", (args) => {
      const [, internalFormat, w, h] = args as unknown as number[];
      if (this.boundRenderbuffer) this.renderbufferBytes.set(this.boundRenderbuffer, w * h * bytesPerPixel(internalFormat));
    });
    a("renderbufferStorageMultisample", (args) => {
      const [, samples, internalFormat, w, h] = args as unknown as number[];
      if (this.boundRenderbuffer) {
        this.renderbufferBytes.set(this.boundRenderbuffer, w * h * bytesPerPixel(internalFormat) * Math.max(1, samples));
      }
    });
  }
}

const trackers = new WeakMap<object, MemoryTracker>();
let installed = false;

/** Watch every WebGL context created from now on. Safe to call more than once. */
export function installMemoryTracking(): void {
  if (installed || typeof HTMLCanvasElement === "undefined") return;
  installed = true;
  const original = HTMLCanvasElement.prototype.getContext as (this: HTMLCanvasElement, ...args: unknown[]) => unknown;
  HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, ...args: unknown[]) {
    const context = original.apply(this, args);
    const kind = args[0];
    if (context && (kind === "webgl2" || kind === "webgl" || kind === "experimental-webgl") && !trackers.has(context)) {
      trackers.set(context, new MemoryTracker(context as GL));
    }
    return context;
  } as typeof HTMLCanvasElement.prototype.getContext;
}

/** Figures for a context created after ``installMemoryTracking``; undefined for any other. */
export function memoryInfo(context: object | null | undefined): MemoryInfo | undefined {
  return context ? trackers.get(context)?.info() : undefined;
}
