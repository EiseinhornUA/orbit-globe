/// <reference lib="webworker" />
/** Propagates every object off the main thread. See ``WorkerRequest`` / ``WorkerReply`` for the protocol. */
import { gstime, makeSatrec, orbitEllipse, stateAt, type Elements, type SatRec } from "./propagation";

export type WorkerRequest =
  | { type: "init"; elements: (Elements | null)[] }
  | { type: "tick"; time: number; selected: number }
  | { type: "orbit"; index: number; time: number };

export type WorkerReply =
  | { type: "ready"; propagable: number }
  /** ``states`` holds x, y, z, vx, vy, vz per object; NaN where there is no position. */
  | { type: "states"; time: number; states: Float32Array; selected: number; selectedSpeed: number }
  /** The orbit as a closed curve in inertial (TEME) axes, metres. */
  | { type: "orbit"; index: number; points: Float64Array };

const STRIDE = 6;
let satrecs: (SatRec | null)[] = [];

self.onmessage = (event: MessageEvent<WorkerRequest>) => {
  const message = event.data;
  if (message.type === "init") {
    satrecs = message.elements.map((el) => (el ? makeSatrec(el) : null));
    post({ type: "ready", propagable: satrecs.filter(Boolean).length });
  } else if (message.type === "tick") {
    const date = new Date(message.time);
    const gmst = gstime(date);
    const states = new Float32Array(satrecs.length * STRIDE).fill(NaN);
    let selectedSpeed = NaN;
    for (let i = 0; i < satrecs.length; i++) {
      const satrec = satrecs[i];
      const state = satrec && stateAt(satrec, date, gmst);
      if (!state) continue;
      states.set([state.x, state.y, state.z, state.vx, state.vy, state.vz], i * STRIDE);
      if (i === message.selected) selectedSpeed = state.speed;
    }
    post({ type: "states", time: message.time, states, selected: message.selected, selectedSpeed }, [states.buffer]);
  } else if (message.type === "orbit") {
    const satrec = satrecs[message.index];
    const points = satrec ? orbitEllipse(satrec, new Date(message.time)) : new Float64Array();
    post({ type: "orbit", index: message.index, points }, [points.buffer]);
  }
};

function post(reply: WorkerReply, transfer: Transferable[] = []): void {
  (self as unknown as DedicatedWorkerGlobalScope).postMessage(reply, transfer);
}
