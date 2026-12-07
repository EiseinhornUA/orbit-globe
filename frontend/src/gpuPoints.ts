/**
 * All orbiting objects as one draw call whose motion is computed on the graphics card.
 *
 * Each point carries the position and velocity the propagation worker last
 * sent. The vertex shader moves it forward by the time since then, decides
 * whether it is in the Earth's shadow, and sizes and fades it by distance. The
 * CPU touches the points only when the worker sends new states (about once a
 * second) or a filter changes, never once per frame.
 *
 * Cesium has no public API for a custom draw call, so this uses its renderer
 * classes directly. They are exported by the package but absent from its type
 * definitions; ``Renderer`` below declares the few members used here.
 */
import * as Cesium from "cesium";
import { BlendingState, BoundingSphere, Cartesian3, ComponentDatatype, Matrix4, PrimitiveType, type Scene } from "cesium";

interface GpuBuffer {
  copyFromArrayView(view: ArrayBufferView, offsetInBytes?: number): void;
}
interface Destroyable {
  destroy(): void;
}
interface Renderer {
  Buffer: {
    createVertexBuffer(options: { context: unknown; typedArray?: ArrayBufferView; sizeInBytes?: number; usage: unknown }): GpuBuffer;
  };
  BufferUsage: { STATIC_DRAW: unknown; DYNAMIC_DRAW: unknown; STREAM_DRAW: unknown };
  VertexArray: new (options: object) => Destroyable;
  ShaderProgram: { fromCache(options: object): Destroyable };
  RenderState: { fromCache(options: object): unknown };
  DrawCommand: new (options: object) => object;
  Pass: { OPAQUE: unknown };
}
const { Buffer, BufferUsage, VertexArray, ShaderProgram, RenderState, DrawCommand, Pass } = Cesium as unknown as Renderer;

/** The part of Cesium's per-frame state a primitive needs. */
interface FrameState {
  passes: { render: boolean };
  commandList: object[];
}

const FLOATS_PER_STATE = 6;
/** Far enough to hold every Earth orbit, so the draw call is never culled. */
const BOUNDING_RADIUS_M = 1e9;

export interface PointLook {
  /** How much of its brightness a point keeps in the Earth's shadow. */
  shadowAlpha: number;
  /** Radius of the cylinder of shadow behind the Earth, metres. */
  shadowRadius: number;
  /** Size multiplier at ``scaleNear`` metres from the camera and at ``scaleFar``; linear in between. */
  scaleNear: number; scaleAtNear: number; scaleFar: number; scaleAtFar: number;
  /** Opacity multiplier is 1 up to ``fadeNear`` metres and falls to ``fadeAtFar`` at ``fadeFar``. */
  fadeNear: number; fadeFar: number; fadeAtFar: number;
}

const f = (n: number): string => (Number.isInteger(n) ? n.toFixed(1) : String(n));

function vertexShader(look: PointLook): string {
  return /* glsl */ `
in vec3 position;   // Earth-fixed metres at the time of the last worker pass
in vec3 velocity;   // metres per second relative to the rotating Earth
in vec4 color;
in float size;      // CSS pixels
in float show;
uniform float u_secondsSincePass;
uniform vec3 u_sunDirection;
out vec4 v_color;

void main() {
  // Objects without a position arrive as NaN; hidden ones have show = 0.
  if (show < 0.5 || isnan(position.x)) {
    gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
    gl_PointSize = 0.0;
    v_color = vec4(0.0);
    return;
  }
  vec3 p = position + velocity * u_secondsSincePass;

  float towardSun = dot(p, u_sunDirection);
  bool shadowed = towardSun < 0.0 && dot(p, p) - towardSun * towardSun < ${f(look.shadowRadius * look.shadowRadius)};

  vec4 eye = czm_view * vec4(p, 1.0);
  gl_Position = czm_projection * eye;
  float distance = length(eye.xyz);

  float scale = mix(${f(look.scaleAtNear)}, ${f(look.scaleAtFar)},
    clamp((distance - ${f(look.scaleNear)}) / ${f(look.scaleFar - look.scaleNear)}, 0.0, 1.0));
  gl_PointSize = size * scale * czm_pixelRatio;

  float fade = mix(1.0, ${f(look.fadeAtFar)},
    clamp((distance - ${f(look.fadeNear)}) / ${f(look.fadeFar - look.fadeNear)}, 0.0, 1.0));
  v_color = vec4(color.rgb, color.a * fade * (shadowed ? ${f(look.shadowAlpha)} : 1.0));
}`;
}

const FRAGMENT_SHADER = /* glsl */ `
in vec4 v_color;

void main() {
  float radius = length(gl_PointCoord - vec2(0.5));
  if (radius > 0.5 || v_color.a <= 0.0) discard;
  float softEdge = 1.0 - smoothstep(0.36, 0.5, radius);
  out_FragColor = vec4(v_color.rgb, v_color.a * softEdge);
}`;

const ATTRIBUTES = { position: 0, velocity: 1, color: 2, size: 3, show: 4 };

export class GpuPoints {
  /** Seconds between the last worker pass and the frame being drawn. Set every frame. */
  secondsSincePass = 0;
  /** Unit vector from the Earth's centre to the Sun, Earth-fixed. Set when it changes. */
  readonly sunDirection = new Cartesian3(1, 0, 0);
  show = true;

  private readonly stateBuffer: GpuBuffer;
  private readonly showBuffer: GpuBuffer;
  private readonly vertexArray: Destroyable;
  private readonly shaderProgram: Destroyable;
  private readonly command: object;
  private destroyed = false;

  /**
   * @param colors four bytes (red, green, blue, opacity) per object
   * @param sizes point diameter in CSS pixels per object
   */
  constructor(scene: Scene, readonly count: number, colors: Uint8Array, sizes: Float32Array, look: PointLook) {
    const { context } = scene as unknown as { context: unknown };
    const bytesPerState = FLOATS_PER_STATE * Float32Array.BYTES_PER_ELEMENT;

    this.stateBuffer = Buffer.createVertexBuffer({
      context, typedArray: new Float32Array(count * FLOATS_PER_STATE).fill(NaN), usage: BufferUsage.STREAM_DRAW,
    });
    this.showBuffer = Buffer.createVertexBuffer({ context, typedArray: new Uint8Array(count), usage: BufferUsage.DYNAMIC_DRAW });
    const colorBuffer = Buffer.createVertexBuffer({ context, typedArray: colors, usage: BufferUsage.STATIC_DRAW });
    const sizeBuffer = Buffer.createVertexBuffer({ context, typedArray: sizes, usage: BufferUsage.STATIC_DRAW });

    const float = ComponentDatatype.FLOAT;
    const byte = ComponentDatatype.UNSIGNED_BYTE;
    this.vertexArray = new VertexArray({
      context,
      attributes: [
        { index: ATTRIBUTES.position, vertexBuffer: this.stateBuffer, componentsPerAttribute: 3, componentDatatype: float, offsetInBytes: 0, strideInBytes: bytesPerState },
        { index: ATTRIBUTES.velocity, vertexBuffer: this.stateBuffer, componentsPerAttribute: 3, componentDatatype: float, offsetInBytes: 12, strideInBytes: bytesPerState },
        { index: ATTRIBUTES.color, vertexBuffer: colorBuffer, componentsPerAttribute: 4, componentDatatype: byte, normalize: true },
        { index: ATTRIBUTES.size, vertexBuffer: sizeBuffer, componentsPerAttribute: 1, componentDatatype: float },
        { index: ATTRIBUTES.show, vertexBuffer: this.showBuffer, componentsPerAttribute: 1, componentDatatype: byte },
      ],
    });
    this.shaderProgram = ShaderProgram.fromCache({
      context, vertexShaderSource: vertexShader(look), fragmentShaderSource: FRAGMENT_SHADER, attributeLocations: ATTRIBUTES,
    });
    this.command = new DrawCommand({
      vertexArray: this.vertexArray,
      shaderProgram: this.shaderProgram,
      primitiveType: PrimitiveType.POINTS,
      count,
      // Drawn after the globe and tested against its depth, so the Earth hides
      // the far side. Points do not write depth: they never hide each other.
      pass: Pass.OPAQUE,
      renderState: RenderState.fromCache({ depthTest: { enabled: true }, depthMask: false, blending: BlendingState.ALPHA_BLEND }),
      uniformMap: {
        u_secondsSincePass: () => this.secondsSincePass,
        u_sunDirection: () => this.sunDirection,
      },
      modelMatrix: Matrix4.IDENTITY,
      boundingVolume: new BoundingSphere(Cartesian3.ZERO, BOUNDING_RADIUS_M),
      cull: false,
      owner: this,
    });
  }

  /** New positions and velocities from the worker: x, y, z, vx, vy, vz per object, NaN where unknown. */
  setStates(states: Float32Array): void {
    if (states.length !== this.count * FLOATS_PER_STATE) {
      throw new Error(`Expected ${this.count * FLOATS_PER_STATE} state values, got ${states.length}.`);
    }
    this.stateBuffer.copyFromArrayView(states);
  }

  /** ``visible[i]`` is 1 for the objects to draw. */
  setVisible(visible: Uint8Array): void {
    if (visible.length !== this.count) throw new Error(`Expected ${this.count} visibility flags, got ${visible.length}.`);
    this.showBuffer.copyFromArrayView(visible);
  }

  /** Called by Cesium once per frame and per pass. */
  update(frameState: FrameState): void {
    if (this.show && frameState.passes.render && this.count > 0) frameState.commandList.push(this.command);
  }

  isDestroyed(): boolean {
    return this.destroyed;
  }

  destroy(): void {
    this.vertexArray.destroy();   // also releases the buffers it owns
    this.shaderProgram.destroy();
    this.destroyed = true;
  }
}
