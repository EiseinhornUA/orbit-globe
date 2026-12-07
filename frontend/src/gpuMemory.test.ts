import { describe, expect, it } from "vitest";
import { MemoryTracker, bytesPerPixel } from "./gpuMemory";

const GL = {
  TEXTURE0: 0x84c0, TEXTURE_2D: 0x0de1, TEXTURE_CUBE_MAP: 0x8513, CUBE_POSITIVE_X: 0x8515, CUBE_NEGATIVE_Z: 0x851a,
  RGBA: 0x1908, RGB: 0x1907, RGBA8: 0x8058, RGBA16F: 0x881a, DEPTH24_STENCIL8: 0x88f0, LUMINANCE: 0x1909,
  UNSIGNED_BYTE: 0x1401, FLOAT: 0x1406, HALF_FLOAT: 0x140b, UNSIGNED_SHORT_5_6_5: 0x8363,
  ARRAY_BUFFER: 0x8892, ELEMENT_ARRAY_BUFFER: 0x8893, RENDERBUFFER: 0x8d41,
};

/** A stand-in for a WebGL context: every call succeeds and does nothing, objects are plain tokens. */
function fakeContext(): WebGL2RenderingContext {
  let id = 0;
  const token = () => ({ id: ++id });
  const noop = () => undefined;
  return {
    drawingBufferWidth: 1000, drawingBufferHeight: 500,
    getContextAttributes: () => ({ depth: true, stencil: true, antialias: false }),
    createTexture: token, createBuffer: token, createRenderbuffer: token, createVertexArray: token,
    activeTexture: noop, bindTexture: noop, texImage2D: noop, texImage3D: noop, texStorage2D: noop, texStorage3D: noop,
    compressedTexImage2D: noop, copyTexImage2D: noop, generateMipmap: noop, deleteTexture: noop,
    bindBuffer: noop, bindBufferBase: noop, bindBufferRange: noop, bufferData: noop, deleteBuffer: noop,
    bindVertexArray: noop, deleteVertexArray: noop,
    bindRenderbuffer: noop, renderbufferStorage: noop, renderbufferStorageMultisample: noop, deleteRenderbuffer: noop,
  } as unknown as WebGL2RenderingContext;
}

function setup() {
  const gl = fakeContext();
  const tracker = new MemoryTracker(gl);
  return { gl, tracker };
}

describe("bytes per pixel", () => {
  it("covers plain, sized, packed and unknown formats", () => {
    expect(bytesPerPixel(GL.RGBA, GL.RGBA, GL.UNSIGNED_BYTE)).toBe(4);
    expect(bytesPerPixel(GL.RGB, GL.RGB, GL.UNSIGNED_BYTE)).toBe(3);
    expect(bytesPerPixel(GL.RGBA, GL.RGBA, GL.FLOAT)).toBe(16);
    expect(bytesPerPixel(GL.RGBA16F, GL.RGBA, GL.HALF_FLOAT)).toBe(8);
    expect(bytesPerPixel(GL.RGB, GL.RGB, GL.UNSIGNED_SHORT_5_6_5)).toBe(2);
    expect(bytesPerPixel(GL.DEPTH24_STENCIL8)).toBe(4);
    expect(bytesPerPixel(0x9999, 0x9999, 0x9999)).toBe(4);
  });
});

describe("textures", () => {
  it("adds up uploads by size, follows the bound texture per unit, and frees on delete", () => {
    const { gl, tracker } = setup();
    const a = gl.createTexture();
    const b = gl.createTexture();
    gl.activeTexture(GL.TEXTURE0);
    gl.bindTexture(GL.TEXTURE_2D, a);
    gl.texImage2D(GL.TEXTURE_2D, 0, GL.RGBA, 256, 256, 0, GL.RGBA, GL.UNSIGNED_BYTE, null);
    gl.activeTexture(GL.TEXTURE0 + 3);
    gl.bindTexture(GL.TEXTURE_2D, b);
    gl.texImage2D(GL.TEXTURE_2D, 0, GL.RGB, GL.RGB, GL.UNSIGNED_BYTE, { width: 100, height: 50 } as unknown as ImageBitmap);
    expect(tracker.info().textures).toBe(256 * 256 * 4 + 100 * 50 * 3);

    gl.texImage2D(GL.TEXTURE_2D, 0, GL.RGB, GL.RGB, GL.UNSIGNED_BYTE, { width: 10, height: 10 } as unknown as ImageBitmap);
    expect(tracker.info().textures).toBe(256 * 256 * 4 + 10 * 10 * 3);   // re-upload replaces, does not add

    gl.deleteTexture(a);
    expect(tracker.info().textures).toBe(10 * 10 * 3);
    expect(tracker.info().counts.textures).toBe(1);
  });

  it("counts mipmaps as a third more and cube faces separately", () => {
    const { gl, tracker } = setup();
    gl.bindTexture(GL.TEXTURE_2D, gl.createTexture());
    gl.texImage2D(GL.TEXTURE_2D, 0, GL.RGBA, 300, 100, 0, GL.RGBA, GL.UNSIGNED_BYTE, null);
    gl.generateMipmap(GL.TEXTURE_2D);
    expect(tracker.info().textures).toBe(120000 + 40000);

    const sky = gl.createTexture();
    gl.bindTexture(GL.TEXTURE_CUBE_MAP, sky);
    for (let face = GL.CUBE_POSITIVE_X; face <= GL.CUBE_NEGATIVE_Z; face++) {
      gl.texImage2D(face, 0, GL.RGBA, 2048, 2048, 0, GL.RGBA, GL.UNSIGNED_BYTE, null);
    }
    expect(tracker.info().textures).toBe(160000 + 6 * 2048 * 2048 * 4);
  });

  it("counts every level of immutable storage", () => {
    const { gl, tracker } = setup();
    gl.bindTexture(GL.TEXTURE_2D, gl.createTexture());
    gl.texStorage2D(GL.TEXTURE_2D, 3, GL.RGBA8, 8, 4);
    expect(tracker.info().textures).toBe((8 * 4 + 4 * 2 + 2 * 1) * 4);
  });
});

describe("buffers", () => {
  it("takes sizes from numbers and arrays, and keeps index buffers per vertex array", () => {
    const { gl, tracker } = setup();
    const vertices = gl.createBuffer();
    gl.bindBuffer(GL.ARRAY_BUFFER, vertices);
    gl.bufferData(GL.ARRAY_BUFFER, new Float32Array(1000), 0x88e4);
    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    const indices = gl.createBuffer();
    gl.bindBuffer(GL.ELEMENT_ARRAY_BUFFER, indices);
    gl.bindVertexArray(null);
    gl.bindVertexArray(vao);                                       // the index buffer comes back with the vertex array
    gl.bufferData(GL.ELEMENT_ARRAY_BUFFER, 600, 0x88e4);
    expect(tracker.info().buffers).toBe(4000 + 600);

    gl.bufferData(GL.ARRAY_BUFFER, new Float32Array(1000), 0x88e4, 100, 50);   // WebGL 2 offset and length
    expect(tracker.info().buffers).toBe(200 + 600);
    gl.deleteBuffer(vertices);
    expect(tracker.info().buffers).toBe(600);
  });
});

describe("render buffers and screen", () => {
  it("multiplies multisampled storage by the sample count and estimates the screen", () => {
    const { gl, tracker } = setup();
    gl.bindRenderbuffer(GL.RENDERBUFFER, gl.createRenderbuffer());
    gl.renderbufferStorageMultisample(GL.RENDERBUFFER, 4, GL.DEPTH24_STENCIL8, 100, 100);
    const info = tracker.info();
    expect(info.renderbuffers).toBe(100 * 100 * 4 * 4);
    expect(info.screen).toBe(1000 * 500 * (4 * 2 + 4));
    expect(info.total).toBe(info.renderbuffers + info.screen);
  });
});

describe("robustness", () => {
  it("never throws from the accounting, even for calls on nothing bound", () => {
    const { gl, tracker } = setup();
    expect(() => gl.texImage2D(GL.TEXTURE_2D, 0, GL.RGBA, GL.RGBA, GL.UNSIGNED_BYTE, null as unknown as ImageBitmap)).not.toThrow();
    expect(() => gl.bufferData(GL.ARRAY_BUFFER, "nonsense" as unknown as number, 0)).not.toThrow();
    expect(() => gl.generateMipmap(GL.TEXTURE_CUBE_MAP)).not.toThrow();
    expect(tracker.info().textures).toBe(0);
  });
  it("still passes calls through and returns what the context returns", () => {
    const { gl } = setup();
    expect(gl.createBuffer()).toEqual({ id: expect.any(Number) });
  });
});
