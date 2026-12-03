"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { fmt } from "@/lib/format";

export interface MeshField { kind: "sequential" | "diverging"; unit: string; range: [number, number]; frames: string[] }
export interface MeshData {
  units: string;
  camera?: "side";  // view hint from the API (e.g. CFD mid-plane: look along -y)
  indices: string;
  // a frame without positions reuses the previous one (static CFD planes / surfaces);
  // a frame with its own indices has its own topology (free surfaces, iso-surfaces)
  frames: { label: string; positions?: string; indices?: string }[];
  fields: Record<string, MeshField>;
  // static geometry drawn in neutral grey around the field (e.g. the bike under the water)
  context?: { indices: string; positions: string };
}

// Reference palette: sequential = one hue (blue 100 -> 700); diverging = blue | grey | red.
const SEQUENTIAL = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"];
const DIVERGING = ["#104281", "#2a78d6", "#86b6ef", "#d7d6d1", "#f2a3a2", "#e34948", "#8f2423"];

function decode<T extends Float32Array | Uint32Array>(b64: string, Ctor: new (b: ArrayBuffer) => T): T {
  const bin = atob(b64);
  const buf = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
  return new Ctor(buf.buffer);
}

function ramp(stops: string[]): (t: number) => THREE.Color {
  const cols = stops.map((s) => new THREE.Color(s));
  return (t: number) => {
    const x = Math.min(1, Math.max(0, t)) * (cols.length - 1);
    const i = Math.min(cols.length - 2, Math.floor(x));
    return cols[i].clone().lerp(cols[i + 1], x - i);
  };
}

export default function MeshViewer({ mesh }: { mesh: MeshData }) {
  const host = useRef<HTMLDivElement>(null);
  const fieldNames = Object.keys(mesh.fields);
  const [field, setField] = useState(fieldNames[0] ?? "");
  const [frame, setFrame] = useState(mesh.frames.length - 1);
  const [playing, setPlaying] = useState(false);
  const [edges, setEdges] = useState(mesh.units === "mm");
  const sceneRef = useRef<{
    geom: THREE.BufferGeometry; renderer: THREE.WebGLRenderer; wire: THREE.LineSegments;
    render: () => void;
  } | null>(null);

  const decoded = useMemo(() => ({
    indices: mesh.indices ? decode(mesh.indices, Uint32Array) : new Uint32Array(0),
    frameIndices: mesh.frames.map((f) => (f.indices ? decode(f.indices, Uint32Array) : null)),
    context: mesh.context ? { indices: decode(mesh.context.indices, Uint32Array),
                              positions: decode(mesh.context.positions, Float32Array) } : null,
    frames: mesh.frames.reduce<Float32Array[]>((acc, f) => {
      acc.push(f.positions ? decode(f.positions, Float32Array) : acc[acc.length - 1]);
      return acc;
    }, []),
    fields: Object.fromEntries(Object.entries(mesh.fields).map(([k, f]) => [
      k, { ...f, values: f.frames.map((b) => decode(b, Float32Array)) },
    ])),
  }), [mesh]);

  // scene setup (once per mesh)
  useEffect(() => {
    const el = host.current!;
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(window.devicePixelRatio);
    renderer.setSize(el.clientWidth, el.clientHeight);
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.add(new THREE.HemisphereLight(0xffffff, 0x666666, 1.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.4);
    scene.add(sun);

    const geom = new THREE.BufferGeometry();
    const last = decoded.frames.length - 1;
    geom.setIndex(new THREE.BufferAttribute(decoded.frameIndices[last] ?? decoded.indices, 1));
    const first = decoded.frames[last];
    geom.setAttribute("position", new THREE.BufferAttribute(first.slice(), 3));
    geom.setAttribute("color", new THREE.BufferAttribute(new Float32Array(first.length), 3));
    geom.computeVertexNormals();
    const meshObj = new THREE.Mesh(geom, new THREE.MeshStandardMaterial({
      vertexColors: true, side: THREE.DoubleSide, roughness: 0.6, metalness: 0.05,
      polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1,
    }));
    scene.add(meshObj);
    const wire = new THREE.LineSegments(new THREE.WireframeGeometry(geom),
      new THREE.LineBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.18 }));
    scene.add(wire);
    let contextGeom: THREE.BufferGeometry | null = null;
    if (decoded.context) {
      contextGeom = new THREE.BufferGeometry();
      contextGeom.setIndex(new THREE.BufferAttribute(decoded.context.indices, 1));
      contextGeom.setAttribute("position", new THREE.BufferAttribute(decoded.context.positions, 3));
      contextGeom.computeVertexNormals();
      scene.add(new THREE.Mesh(contextGeom, new THREE.MeshStandardMaterial({
        color: 0x9a9893, side: THREE.DoubleSide, roughness: 0.7 })));
    }

    // Z is up for both products; fit the camera to the context (if any) or the first frame
    const fit = contextGeom ?? geom;
    fit.computeBoundingSphere();
    const { center, radius } = fit.boundingSphere!;
    const camera = new THREE.PerspectiveCamera(35, el.clientWidth / el.clientHeight, radius / 100, radius * 100);
    camera.up.set(0, 0, 1);
    // three-quarter view from behind (+x is downstream for aero bodies)
    const dir = mesh.camera === "side" ? new THREE.Vector3(0, -2.6, 0.15) : new THREE.Vector3(1.5, -2.3, 1.3);
    camera.position.copy(center).add(dir.multiplyScalar(radius * (mesh.camera === "side" ? 0.95 : 1.15)));
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.copy(center);
    controls.update();

    const render = () => {
      sun.position.copy(camera.position);
      renderer.render(scene, camera);
    };
    controls.addEventListener("change", render);
    const ro = new ResizeObserver(() => {
      renderer.setSize(el.clientWidth, el.clientHeight);
      camera.aspect = el.clientWidth / el.clientHeight;
      camera.updateProjectionMatrix();
      render();
    });
    ro.observe(el);
    sceneRef.current = { geom, renderer, wire, render };
    render();
    return () => {
      ro.disconnect();
      controls.dispose();
      geom.dispose();
      contextGeom?.dispose();
      renderer.dispose();
      el.removeChild(renderer.domElement);
      sceneRef.current = null;
    };
  }, [decoded]);

  // frame / field / edges updates
  useEffect(() => {
    const s = sceneRef.current;
    if (!s) return;
    const own = decoded.frameIndices[frame];
    if (own) {
      // per-frame topology: swap the buffers instead of updating them in place
      s.geom.setIndex(new THREE.BufferAttribute(own, 1));
      s.geom.setAttribute("position", new THREE.BufferAttribute(decoded.frames[frame].slice(), 3));
      s.geom.setAttribute("color", new THREE.BufferAttribute(new Float32Array(decoded.frames[frame].length), 3));
      // computeVertexNormals() reuses an existing normal buffer, sized for the old vertex count
      s.geom.deleteAttribute("normal");
    } else {
      const pos = s.geom.getAttribute("position") as THREE.BufferAttribute;
      (pos.array as Float32Array).set(decoded.frames[frame]);
      pos.needsUpdate = true;
    }
    s.geom.computeVertexNormals();
    // three.js culls by the cached bounding sphere: a surface that moved would vanish
    s.geom.computeBoundingSphere();

    const col = s.geom.getAttribute("color") as THREE.BufferAttribute;
    const arr = col.array as Float32Array;
    const f = decoded.fields[field];
    if (f) {
      const vals = f.values[Math.min(frame, f.values.length - 1)];
      const [lo, hi] = f.range;
      const map = ramp(f.kind === "diverging" ? DIVERGING : SEQUENTIAL);
      for (let i = 0; i < vals.length; i++) {
        const c = map((vals[i] - lo) / (hi - lo || 1));
        arr[3 * i] = c.r; arr[3 * i + 1] = c.g; arr[3 * i + 2] = c.b;
      }
    } else {
      arr.fill(0.7);
    }
    col.needsUpdate = true;
    s.wire.geometry.dispose();
    s.wire.geometry = new THREE.WireframeGeometry(s.geom);
    s.wire.visible = edges;
    s.render();
  }, [decoded, frame, field, edges]);

  useEffect(() => {
    if (!playing) return;
    const t = setInterval(() => setFrame((f) => (f + 1) % decoded.frames.length), 180);
    return () => clearInterval(t);
  }, [playing, decoded.frames.length]);

  const f = mesh.fields[field];
  const stops = f?.kind === "diverging" ? DIVERGING : SEQUENTIAL;
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="row">
          {fieldNames.length > 0 && (
            <label className="row secondary" style={{ gap: 6 }}>Field
              <select value={field} onChange={(e) => setField(e.target.value)}>
                {fieldNames.map((n) => <option key={n}>{n}</option>)}
              </select>
            </label>
          )}
          <label className="row secondary" style={{ gap: 4 }}>
            <input type="checkbox" checked={edges} onChange={(e) => setEdges(e.target.checked)} /> Mesh lines
          </label>
        </div>
        {f && (
          <div className="colorbar" aria-label={`${field} color scale`}>
            <span className="num">{fmt(f.range[0])}</span>
            <span className="bar" style={{ width: 200, background: `linear-gradient(90deg, ${stops.join(",")})` }} />
            <span className="num">{fmt(f.range[1])}{f.unit ? ` ${f.unit}` : ""}</span>
          </div>
        )}
      </div>
      <div className="viewer" ref={host} />
      {decoded.frames.length > 1 && (
        <div className="row">
          <button onClick={() => setPlaying((p) => !p)} style={{ width: 70 }}>{playing ? "Pause" : "Play"}</button>
          <input type="range" min={0} max={decoded.frames.length - 1} value={frame} style={{ flex: 1 }}
                 onChange={(e) => { setPlaying(false); setFrame(Number(e.target.value)); }} aria-label="Animation frame" />
          <span className="muted num" style={{ minWidth: 90, textAlign: "right" }}>
            {mesh.frames[frame]?.label?.startsWith("t =") ? mesh.frames[frame].label
              : `frame ${frame + 1}/${decoded.frames.length}`}
          </span>
        </div>
      )}
      <p className="muted" style={{ margin: 0, fontSize: 12 }}>Drag to rotate, scroll to zoom, right-drag to pan. Units: {mesh.units}.</p>
    </div>
  );
}
