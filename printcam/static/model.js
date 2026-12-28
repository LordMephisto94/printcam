// The 3D view of the running print, with a nozzle that follows the real one.
// The server sends the printed lines once (gcode_model.py) and then where the
// nozzle is, four times a second. Finished layers are kept as a picture and
// only redrawn when the view turns, so watching costs a phone very little.
const $ = (id) => document.getElementById(id);
const DELAY = 450;           // ms behind the newest position, so movement between them is smooth
const STRIDE = 16;           // bytes per printed segment on the GPU
const HEAVY = 120000;        // segments: past this, drop inner detail while the view is turning
const OUTER = 1, SURFACE = 4;
const COLORS = {
  done: [0.70, 0.64, 0.90], now: [0.93, 0.36, 0.98], ghost: [0.17, 0.14, 0.31],
  bed: [0.075, 0.06, 0.15], grid: [0.20, 0.16, 0.37], nozzle: [0.93, 0.80, 0.55],
};

let allowed = true;          // false in the cameras-only view: nothing is loaded or drawn
let latest = null;           // the last thing the server said, for when the model comes back
let info = null;             // what the server last said about the model
let model = null;            // the parsed print
let loading = 0;
let mode = localStorage.getItem('printcam-model-mode') === 'layer' ? 'layer' : '3d';
let moving = false;          // dragging moves the model instead of turning it
let gl3d = null;
let samples = [];            // recent nozzle positions
let walk = null;             // the stretch of printed path between two of them
let onScreen = false;
let dirty = true;
let raf = 0;
let lastDraw = 0;
let shownLayer = '';

// ---------- the model file ----------
function parse(buf) {
  const dv = new DataView(buf);
  if (dv.getUint32(0, false) !== 0x50434d31) throw new Error('not a model');
  const hl = dv.getUint32(4, true);
  const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, hl)));
  const table = 8 + hl, xy = new Int16Array(buf, table + head.paths * 12, head.points * 2);
  const total = head.points - head.paths;
  const pathStart = new Uint32Array(head.paths + 1);
  const layerSeg = new Uint32Array(head.layers + 2), layerShell = new Uint32Array(head.layers + 2);
  const layerZ = new Float32Array(head.layers + 2);
  let shellCount = 0;
  const isShell = (k) => k !== 2 && k !== 3;
  for (let i = 0; i < head.paths; i++) {
    if (isShell(dv.getUint8(table + i * 12 + 4))) shellCount += dv.getUint32(table + i * 12 + 8, true) - 1;
  }
  const make = (n) => { const b = new ArrayBuffer(n * STRIDE); return {b, s: new Int16Array(b), u: new Uint16Array(b), c: new Uint8Array(b), n: 0}; };
  const all = make(total), shell = make(shellCount);
  const put = (o, p, z, layer, h, w, kind) => {
    const at = o.n++, s = at * 8, c = at * 16;
    o.s[s] = xy[p * 2]; o.s[s + 1] = xy[p * 2 + 1]; o.s[s + 2] = xy[p * 2 + 2]; o.s[s + 3] = xy[p * 2 + 3];
    o.u[s + 4] = z; o.u[s + 5] = layer;
    o.c[c + 12] = h; o.c[c + 13] = w; o.c[c + 14] = kind;
  };
  let point = 0, seen = 0;
  for (let i = 0; i < head.paths; i++) {
    const r = table + i * 12;
    const layer = dv.getUint16(r, true), z = dv.getUint16(r + 2, true), kind = dv.getUint8(r + 4);
    const h = dv.getUint8(r + 5), w = dv.getUint8(r + 6), n = dv.getUint32(r + 8, true);
    while (seen < layer) { seen++; layerSeg[seen] = all.n; layerShell[seen] = shell.n; layerZ[seen] = z / 100; }
    pathStart[i] = point;
    for (let k = point; k < point + n - 1; k++) {
      put(all, k, z, layer, h, w, kind);
      if (isShell(kind)) put(shell, k, z, layer, h, w, kind);
    }
    point += n;
  }
  pathStart[head.paths] = point;
  while (++seen <= head.layers + 1) { layerSeg[seen] = all.n; layerShell[seen] = shell.n; }
  return {...head, xy, pathStart, layerSeg, layerShell, layerZ, all, shell, total};
}

// Largest i with list[i] <= v.
function below(list, v, lo, hi) {
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (list[m] <= v) lo = m; else hi = m - 1; }
  return lo;
}
// Point index (with a fraction) -> segment number, how much of it is printed, and the layer.
function locate(u) {
  const k = Math.min(model.points - 1, Math.max(0, Math.floor(u)));
  const path = below(model.pathStart, k, 0, model.paths - 1);
  const atEnd = k === model.pathStart[path + 1] - 1;
  const seg = Math.min(model.total - 1, k - path - (atEnd ? 1 : 0));
  return {seg, frac: atEnd ? 1 : u - k, layer: below(model.layerSeg, seg, 1, model.layers)};
}
function pointAt(u) {
  const k = Math.min(model.points - 1, Math.floor(u)), n = Math.min(model.points - 1, k + 1), t = u - k, xy = model.xy;
  return [(xy[k * 2] + (xy[n * 2] - xy[k * 2]) * t) / 100, (xy[k * 2 + 1] + (xy[n * 2 + 1] - xy[k * 2 + 1]) * t) / 100];
}

// ---------- following the nozzle ----------
// Where the nozzle was DELAY ms ago: along the printed line while printing, straight across otherwise.
function headNow(now) {
  if (!samples.length) return null;
  const t = now - DELAY;
  while (samples.length > 2 && samples[1].t <= t) samples.shift();
  const a = samples[0], b = samples[1];
  if (!b || t <= a.t) return {pos: a.p, u: a.u, moving: Boolean(b)};
  const f = Math.min(1, (t - a.t) / Math.max(1, b.t - a.t));
  const z = a.p[2] + (b.p[2] - a.p[2]) * f;
  if (b.out && b.u > a.u && b.u - a.u < 600) {
    if (!walk || walk.a !== a || walk.b !== b) {
      const us = [a.u], ds = [0];
      let p = pointAt(a.u);
      for (let k = Math.floor(a.u) + 1; ; k++) {
        const u = Math.min(k, b.u), q = pointAt(u);
        us.push(u); ds.push(ds[ds.length - 1] + Math.hypot(q[0] - p[0], q[1] - p[1]));
        p = q;
        if (u >= b.u) break;
      }
      walk = {a, b, us, ds};
    }
    const {us, ds} = walk, want = f * ds[ds.length - 1], i = Math.min(us.length - 2, below(ds, want, 0, ds.length - 1));
    const part = ds[i + 1] > ds[i] ? Math.min(1, (want - ds[i]) / (ds[i + 1] - ds[i])) : 1;
    const u = us[i] + (us[i + 1] - us[i]) * part;
    return {pos: [...pointAt(u), z], u, moving: true};
  }
  return {pos: [a.p[0] + (b.p[0] - a.p[0]) * f, a.p[1] + (b.p[1] - a.p[1]) * f, z], u: f >= 1 ? b.u : a.u, moving: f < 1};
}

// ---------- small matrix helpers (column-major) ----------
const mul = (a, b) => {
  const o = new Float32Array(16);
  for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) for (let k = 0; k < 4; k++) o[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k];
  return o;
};
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const unit = (a) => { const l = Math.hypot(...a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };

// ---------- shaders ----------
// Each printed segment is a flat strip turned to face the viewer and shaded like
// a round bead. Beads thinner than a pixel are shaded as part of the wall they form.
const LINE_VS = `#version 300 es
layout(location=0) in vec4 aEnds;
layout(location=1) in uvec2 aPlace;
layout(location=2) in uvec4 aShape;
uniform mat4 uVP; uniform vec3 uEye; uniform float uPx; uniform int uCut; uniform float uFrac; uniform int uLayer;
out vec3 vSide; out vec3 vFront; out vec3 vWall; out float vAcross; out float vRound;
flat out int vNow; flat out float vShade;
void main() {
  float h = float(aShape.x) / 100., w = float(aShape.y) / 100., z = float(aPlace.x) / 100. - h * .5;
  vec3 a = vec3(aEnds.xy / 100., z), b = vec3(aEnds.zw / 100., z);
  if (gl_InstanceID == uCut) b = mix(a, b, uFrac);
  vec3 d = b - a; float len = length(d); d = len > 1e-4 ? d / len : vec3(1., 0., 0.);
  float across = (gl_VertexID & 1) == 0 ? -1. : 1.;
  vec3 p = gl_VertexID < 2 ? a - d * w * .3 : b + d * w * .3;
  vec3 view = uEye - p; float dist = length(view); view /= dist;
  vec3 s = cross(d, view); float sl = length(s); s = sl > 1e-3 ? s / sl : vec3(-d.y, d.x, 0.);
  float half_ = .5 * length(vec2(length(s.xy) * w, s.z * h)) * 1.06, px = half_ * uPx / dist;
  half_ = max(half_, .55 * dist / uPx);
  vec3 side = vec3(d.y, -d.x, 0.); side *= dot(side, view) < 0. ? -1. : 1.;
  float up = aShape.z == 4u ? 1. : smoothstep(.35, .95, abs(view.z));
  vSide = s; vFront = cross(s, d); vWall = normalize(mix(side, vec3(0., 0., view.z < 0. ? -1. : 1.), up));
  vAcross = across; vRound = smoothstep(.8, 3., px);
  vNow = int(aPlace.y) == uLayer ? 1 : 0;
  vShade = aShape.z == 3u ? .8 : aShape.z == 5u ? .62 : aShape.z == 2u ? .9 : 1.;
  gl_Position = uVP * vec4(p + s * across * half_, 1.);
}`;
const LINE_FS = `#version 300 es
precision mediump float;
in vec3 vSide; in vec3 vFront; in vec3 vWall; in float vAcross; in float vRound;
flat in int vNow; flat in float vShade;
uniform vec3 uDone, uNowColor, uLight; uniform bool uGhost;
out vec4 o;
void main() {
  if (uGhost) { o = vec4(uDone, 1.); return; }
  vec3 bead = vSide * vAcross + vFront * sqrt(max(0., 1. - vAcross * vAcross));
  vec3 n = normalize(mix(vWall, bead, vRound));
  float l = .34 + .56 * max(0., dot(n, uLight)) + .16 * max(0., n.z);
  o = vec4((vNow == 1 ? uNowColor * (l * .6 + .42) : uDone * vShade * l), 1.);
}`;
const MESH_VS = `#version 300 es
layout(location=0) in vec3 aPos; layout(location=1) in vec3 aNormal;
uniform mat4 uVP; uniform vec3 uAt; out vec3 vN;
void main() { vN = aNormal; gl_Position = uVP * vec4(aPos + uAt, 1.); }`;
const MESH_FS = `#version 300 es
precision mediump float;
in vec3 vN; uniform vec3 uColor, uLight; uniform bool uFlat; out vec4 o;
void main() { o = vec4(uColor * (uFlat ? 1. : .4 + .7 * max(0., dot(normalize(vN), uLight))), 1.); }`;

function lathe(profile, sides) {
  const v = [];
  for (let i = 0; i < profile.length - 1; i++) {
    const [r0, z0] = profile[i], [r1, z1] = profile[i + 1];
    const nl = Math.hypot(z1 - z0, r0 - r1) || 1, nr = (z1 - z0) / nl, nz = (r0 - r1) / nl;
    for (let s = 0; s < sides; s++) {
      const p = [s, s + 1].map((k) => [Math.cos(k / sides * 2 * Math.PI), Math.sin(k / sides * 2 * Math.PI)]);
      const at = (q, r, z) => v.push(q[0] * r, q[1] * r, z, q[0] * nr, q[1] * nr, nz);
      at(p[0], r0, z0); at(p[1], r0, z0); at(p[1], r1, z1);
      at(p[0], r0, z0); at(p[1], r1, z1); at(p[0], r1, z1);
    }
  }
  return new Float32Array(v);
}

// How far along a line of sight the first printed line is. Failing that, the
// first line still to come, or the bed. NaN when there's nothing there.
function surface(eye, d, printed) {
  const {s, u} = model.all, n = model.total;
  const look = (from, to) => {
    let best = Infinity;
    for (let i = from; i < to; i++) {
      const j = i * 8, ax = s[j] / 100 - eye[0], ay = s[j + 1] / 100 - eye[1], az = u[j + 4] / 100 - eye[2];
      const vx = (s[j + 2] - s[j]) / 100, vy = (s[j + 3] - s[j + 1]) / 100;
      const b = d[0] * vx + d[1] * vy, da = d[0] * ax + d[1] * ay + d[2] * az, low = vx * vx + vy * vy - b * b;
      const q = low > 1e-9 ? Math.max(0, Math.min(1, (b * da - vx * ax - vy * ay) / low)) : 0;
      const px = ax + vx * q, py = ay + vy * q, t = da + b * q;
      if (t > 0 && t < best && px * px + py * py + az * az - t * t < 0.16) best = t;
    }
    return best;
  };
  let t = look(0, printed);
  if (t === Infinity) t = look(printed, n);
  if (t < Infinity) return t;
  t = -eye[2] / d[2];
  const x = eye[0] + d[0] * t, y = eye[1] + d[1] * t, [bx, by] = info.bed;
  return t > 0 && x >= 0 && y >= 0 && x <= bx && y <= by ? t : NaN;
}

class View3D {
  constructor(canvas) {
    this.canvas = canvas;
    const gl = this.gl = canvas.getContext('webgl2', {alpha: false, antialias: false, depth: false, powerPreference: 'low-power'});
    if (!gl) throw new Error('no WebGL2');
    this.lines = this.program(LINE_VS, LINE_FS);
    this.mesh = this.program(MESH_VS, MESH_FS);
    this.vaoAll = gl.createVertexArray(); this.vaoShell = gl.createVertexArray();
    this.bufAll = gl.createBuffer(); this.bufShell = gl.createBuffer();
    this.nozzle = this.meshOf(lathe([[0.35, 0], [2.6, 3.4], [3.4, 3.4], [3.4, 6], [5.5, 6], [5.5, 15], [0, 15]], 20));
    this.fast = false;
    this.key = '';
    this.home();
    this.input();
  }
  program(vs, fs) {
    const gl = this.gl, p = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(p, s);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(gl.getProgramInfoLog(p));
    const u = {};
    for (let i = 0, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS) || 0; i < n; i++) {
      const name = gl.getActiveUniform(p, i).name;
      u[name] = gl.getUniformLocation(p, name);
    }
    return {p, u};
  }
  meshOf(data) {
    const gl = this.gl, vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 24, 0);
    gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 24, 12);
    return {vao, n: data.length / 6};
  }
  load(m, bed) {
    const gl = this.gl;
    for (const [buf, data] of [[this.bufAll, m.all.b], [this.bufShell, m.shell.b]]) {
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    }
    const [bx, by] = bed, plate = [], grid = [];
    for (const [x, y] of [[0, 0], [bx, 0], [bx, by], [0, 0], [bx, by], [0, by]]) plate.push(x, y, -0.15, 0, 0, 1);
    for (let x = 0; x <= bx; x += 20) grid.push(x, 0, 0, 0, 0, 1, x, by, 0, 0, 0, 1);
    for (let y = 0; y <= by; y += 20) grid.push(0, y, 0, 0, 0, 1, bx, y, 0, 0, 0, 1);
    this.plate = this.meshOf(new Float32Array(plate)); this.grid = this.meshOf(new Float32Array(grid));
    this.box = m.box;
    this.home();
  }
  home() { this.yaw = -0.6; this.pitch = 0.5; this.zoom = 1; this.at = null; this.fast = false; this.key = ''; dirty = true; }
  turn(dx, dy) {
    this.yaw -= dx; this.pitch = Math.max(-1.5, Math.min(1.5, this.pitch + dy)); this.moved();
  }
  // x, y: the spot on screen to zoom towards, so it stays under the pointer.
  zoomBy(f, x, y) {
    const before = this.zoom;
    const full = (this.dist || 0) * before;  // how far away zoom 1 is; stop about 6 mm from the surface
    this.zoom = Math.max(Math.min(0.6, before), Math.min(Math.max(12, full / 6), before * f));
    f = this.zoom / before;
    if (x !== undefined) {
      const r = this.canvas.getBoundingClientRect();
      this.shift((r.left + r.width / 2 - x) * (1 - 1 / f), (r.top + r.height / 2 - y) * (1 - 1 / f));
    }
    this.mm /= f; this.dist /= f;
    this.moved();
  }
  // Makes the surface under the pointer the thing to zoom to, slide and turn around.
  // The picture itself doesn't change: only the distance to the middle of the view does.
  aim(x, y) {
    if (!this.w || !model) return;
    this.camera();
    const r = this.canvas.getBoundingClientRect(), k = this.mm / this.dist, {eye, back, right, up} = this;
    const ox = x === undefined ? 0 : (x - r.left - r.width / 2) * k, oy = y === undefined ? 0 : (r.top + r.height / 2 - y) * k;
    const t = surface(eye, unit([0, 1, 2].map((i) => right[i] * ox + up[i] * oy - back[i])), this.printed);
    const depth = t / Math.hypot(1, ox, oy);
    if (!(depth > 1) || this.zoom * this.dist / depth < 0.6) return;
    this.at = eye.map((v, i) => v - back[i] * depth);
    this.zoom *= this.dist / depth; this.mm = k * depth; this.dist = depth;
  }
  // Slides the model by this many pixels, never so far that it's lost.
  shift(dx, dy) {
    if (!this.at || !this.mm) return;
    const [x0, y0, x1, y1, z1] = this.box, m = 0.15 * Math.hypot(x1 - x0, y1 - y0, z1);
    const low = [x0 - m, y0 - m, -m], high = [x1 + m, y1 + m, z1 + m];
    this.at = this.at.map((v, i) => Math.max(Math.min(low[i], v), Math.min(Math.max(high[i], v), v + (this.up[i] * dy - this.right[i] * dx) * this.mm)));
    this.moved();
  }
  moved() {
    this.key = ''; this.fast = model && model.total > HEAVY; dirty = true;
    clearTimeout(this.settle);
    this.settle = setTimeout(() => { this.fast = false; this.key = ''; dirty = true; wake(); }, 250);
    wake();
  }
  input() {
    const c = this.canvas, down = new Map();
    let pinch = 0, mid = null, slide = false, wheeled = 0;
    const gap = () => { const [a, b] = [...down.values()]; return Math.hypot(a.x - b.x, a.y - b.y); };
    const middle = () => { const [a, b] = [...down.values()]; return {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2}; };
    c.addEventListener('pointerdown', (e) => {
      down.set(e.pointerId, {x: e.clientX, y: e.clientY}); c.setPointerCapture(e.pointerId);
      slide = moving || e.shiftKey || e.button === 2;
      if (down.size === 2) { pinch = gap(); mid = middle(); this.aim(mid.x, mid.y); } else if (slide) this.aim(e.clientX, e.clientY);
    });
    c.addEventListener('pointermove', (e) => {
      const p = down.get(e.pointerId);
      if (!p) return;
      const dx = e.clientX - p.x, dy = e.clientY - p.y;
      p.x = e.clientX; p.y = e.clientY;
      if (down.size === 1) { if (slide) this.shift(dx, dy); else this.turn(dx * 0.008, dy * 0.008); }
      else if (down.size === 2) {
        const g = gap(), to = middle();
        if (pinch) { this.shift(to.x - mid.x, to.y - mid.y); this.zoomBy(g / pinch, to.x, to.y); }
        pinch = g; mid = to;
      }
    });
    for (const n of ['pointerup', 'pointercancel']) c.addEventListener(n, (e) => { down.delete(e.pointerId); pinch = 0; });
    c.addEventListener('contextmenu', (e) => e.preventDefault());  // right-drag moves the model
    // Two fingers are for the model, one can still scroll the page.
    for (const n of ['touchstart', 'touchmove']) c.addEventListener(n, (e) => { if (e.touches.length > 1 && e.cancelable) e.preventDefault(); }, {passive: false});
    // Plain scrolling stays with the page unless the view is in use, so nobody gets stuck on it.
    c.addEventListener('wheel', (e) => {
      if (document.activeElement !== c && !e.ctrlKey && !document.fullscreenElement) return;
      e.preventDefault();
      if (e.timeStamp - wheeled > 250) this.aim(e.clientX, e.clientY);
      wheeled = e.timeStamp;
      this.zoomBy(Math.exp(-e.deltaY * 0.0015), e.clientX, e.clientY);
    }, {passive: false});
    c.addEventListener('keydown', (e) => {
      const go = (x, y) => () => { if (moving || e.shiftKey) { this.aim(); this.shift(x * 40, -y * 40); } else this.turn(x * 0.12, y * 0.12); };
      const zoom = (f) => () => { this.aim(); this.zoomBy(f); };
      const act = {ArrowLeft: go(-1, 0), ArrowRight: go(1, 0), ArrowUp: go(0, 1), ArrowDown: go(0, -1),
        '+': zoom(1.2), '=': zoom(1.2), '-': zoom(1 / 1.2)}[e.key];
      if (act && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); act(); }
    });
  }
  size() {
    const r = this.canvas.getBoundingClientRect(), k = Math.max(1.5, Math.min(2, devicePixelRatio || 1));
    const w = Math.max(2, Math.round(r.width * k)), h = Math.max(2, Math.round(r.height * k));
    if (this.w === w && this.h === h) return;
    this.w = this.canvas.width = w; this.h = this.canvas.height = h;
    const gl = this.gl;
    for (const f of this.targets || []) { gl.deleteFramebuffer(f.fb); gl.deleteRenderbuffer(f.c); gl.deleteRenderbuffer(f.d); }
    this.targets = [0, 1].map(() => {
      const fb = gl.createFramebuffer(), c = gl.createRenderbuffer(), d = gl.createRenderbuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
      gl.bindRenderbuffer(gl.RENDERBUFFER, c); gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA8, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, c);
      gl.bindRenderbuffer(gl.RENDERBUFFER, d); gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, d);
      return {fb, c, d};
    });
    this.key = '';
  }
  camera() {
    const [x0, y0, x1, y1, z1] = this.box, c = this.at ||= [(x0 + x1) / 2, (y0 + y1) / 2, z1 * 0.45];
    const r = Math.max(15, Math.hypot(x1 - x0, y1 - y0, z1) / 2) * 1.12, fov = 0.6, aspect = this.w / this.h;
    const dist = r / Math.sin(fov / 2) / Math.min(1, aspect) / this.zoom;
    const cp = Math.cos(this.pitch);
    const back = [Math.sin(this.yaw) * cp, -Math.cos(this.yaw) * cp, Math.sin(this.pitch)];
    const eye = [c[0] + back[0] * dist, c[1] + back[1] * dist, c[2] + back[2] * dist];
    const s = unit(cross([0, 0, 1], back)), u = cross(back, s);
    const view = new Float32Array([s[0], u[0], back[0], 0, s[1], u[1], back[1], 0, s[2], u[2], back[2], 0, -dot(s, eye), -dot(u, eye), -dot(back, eye), 1]);
    const f = 1 / Math.tan(fov / 2), near = Math.max(1, dist - 400), far = dist + 500;
    const proj = new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, 2 * far * near / (near - far), 0]);
    this.vp = mul(proj, view); this.eye = eye; this.px = f * this.h / 2;
    this.right = s; this.up = u; this.back = back; this.dist = dist; this.mm = 2 * dist / f / this.canvas.clientHeight;  // mm per pixel at the middle
    this.light = unit([back[0] * 0.55 + u[0] * 0.5 - s[0] * 0.5, back[1] * 0.55 + u[1] * 0.5 - s[1] * 0.5, back[2] * 0.55 + u[2] * 0.5 - s[2] * 0.5]);
  }
  segments(shell, from, to, layer, {frac = 1, ghost = false} = {}) {
    if (to <= from) return;
    const gl = this.gl, {p, u} = this.lines, at = from * STRIDE;
    gl.useProgram(p);
    gl.bindVertexArray(shell ? this.vaoShell : this.vaoAll);
    gl.bindBuffer(gl.ARRAY_BUFFER, shell ? this.bufShell : this.bufAll);
    gl.vertexAttribPointer(0, 4, gl.SHORT, false, STRIDE, at);
    gl.vertexAttribIPointer(1, 2, gl.UNSIGNED_SHORT, STRIDE, at + 8);
    gl.vertexAttribIPointer(2, 4, gl.UNSIGNED_BYTE, STRIDE, at + 12);
    for (let i = 0; i < 3; i++) { gl.enableVertexAttribArray(i); gl.vertexAttribDivisor(i, 1); }
    gl.uniformMatrix4fv(u.uVP, false, this.vp); gl.uniform3fv(u.uEye, this.eye); gl.uniform1f(u.uPx, this.px);
    gl.uniform3fv(u.uLight, this.light); gl.uniform3fv(u.uNowColor, COLORS.now);
    gl.uniform3fv(u.uDone, ghost ? COLORS.ghost : COLORS.done); gl.uniform1i(u.uGhost, ghost ? 1 : 0);
    gl.uniform1i(u.uLayer, layer); gl.uniform1i(u.uCut, frac < 1 ? to - from - 1 : -1); gl.uniform1f(u.uFrac, frac);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, to - from);
  }
  solid(m, color, at = [0, 0, 0], type = this.gl.TRIANGLES, flat = false) {
    const gl = this.gl, {p, u} = this.mesh;
    gl.useProgram(p); gl.bindVertexArray(m.vao);
    gl.uniformMatrix4fv(u.uVP, false, this.vp); gl.uniform3fv(u.uAt, at); gl.uniform3fv(u.uColor, color);
    gl.uniform3fv(u.uLight, this.light); gl.uniform1i(u.uFlat, flat ? 1 : 0);
    gl.drawArrays(type, 0, m.n);
  }
  draw(where, head) {
    const gl = this.gl;
    this.size();
    if (gl.isContextLost()) return;
    const m = model, all = !where, layer = all ? m.layers + 1 : where.layer;
    this.printed = all ? m.total : where.seg + 1;
    const [base, work] = this.targets, key = `${layer}|${this.fast}`;
    gl.viewport(0, 0, this.w, this.h);
    gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL);
    if (key !== this.key) {
      this.key = key;
      this.camera();
      gl.bindFramebuffer(gl.FRAMEBUFFER, base.fb);
      gl.clearColor(0.051, 0.039, 0.11, 1); gl.clearDepth(1);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      // From underneath, the bed would hide the print: leave only its grid.
      const under = this.eye[2] < 0;
      if (!under) this.solid(this.plate, COLORS.bed, undefined, undefined, true);
      this.solid(this.grid, COLORS.grid, undefined, gl.LINES, true);
      if (this.fast) {
        const full = Math.max(1, layer - 3);
        this.segments(true, 0, m.layerShell[full], 0);
        this.segments(false, m.layerSeg[full], m.layerSeg[layer], 0);
        if (under) this.segments(false, 0, m.layerSeg[Math.min(3, full)], 0);
      } else this.segments(false, 0, m.layerSeg[layer], 0);
      if (!all) {
        // MAX keeps overlapping outlines one even tint instead of building up to solid.
        gl.enable(gl.BLEND); gl.blendEquation(gl.MAX); gl.depthMask(false);
        this.segments(true, m.layerShell[Math.min(layer + 1, m.layers + 1)], m.shell.n, 0, {ghost: true});
        gl.disable(gl.BLEND); gl.blendEquation(gl.FUNC_ADD); gl.depthMask(true);
      }
    }
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, base.fb); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, work.fb);
    gl.blitFramebuffer(0, 0, this.w, this.h, 0, 0, this.w, this.h, gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT, gl.NEAREST);
    gl.bindFramebuffer(gl.FRAMEBUFFER, work.fb);
    if (!all) this.segments(false, m.layerSeg[layer], where.seg + 1, layer, {frac: where.frac});
    if (head) this.solid(this.nozzle, COLORS.nozzle, head);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, work.fb); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, null);
    gl.blitFramebuffer(0, 0, this.w, this.h, 0, 0, this.w, this.h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
  }
}

// ---------- the current layer, flat ----------
const flat = {key: '', upTo: 0, back: document.createElement('canvas')};
function drawLayer(canvas, where, head) {
  const r = canvas.getBoundingClientRect(), k = Math.min(2, devicePixelRatio || 1);
  const w = Math.max(2, Math.round(r.width * k)), h = Math.max(2, Math.round(r.height * k));
  const m = model, layer = where ? where.layer : m.layers;
  const from = m.layerSeg[layer], end = m.layerSeg[layer + 1], done = where ? where.seg : end;
  const [x0, y0, x1, y1] = m.box, pad = 18 * k, room = 56 * k;
  const sc = Math.min((w - pad * 2) / Math.max(1, x1 - x0), (h - room * 2) / Math.max(1, y1 - y0));
  const X = (x) => w / 2 + (x - (x0 + x1) / 2) * sc, Y = (y) => h / 2 - (y - (y0 + y1) / 2) * sc;
  const s = m.all.s, line = (c, i) => { c.moveTo(X(s[i * 8] / 100), Y(s[i * 8 + 1] / 100)); c.lineTo(X(s[i * 8 + 2] / 100), Y(s[i * 8 + 3] / 100)); };
  const key = `${m.id}|${layer}|${w}x${h}`;
  const b = flat.back.getContext('2d');
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  if (flat.key !== key || done < flat.upTo) {
    flat.key = key; flat.upTo = from;
    flat.back.width = w; flat.back.height = h;
    b.fillStyle = '#0d0a1c'; b.fillRect(0, 0, w, h);
    b.lineCap = 'round'; b.lineWidth = Math.max(1, 0.4 * sc);
    b.strokeStyle = '#3a2f68';
    b.beginPath(); for (let i = from; i < end; i++) line(b, i); b.stroke();
  }
  if (done > flat.upTo) {
    b.strokeStyle = '#c4b5fd';
    b.beginPath(); for (let i = flat.upTo; i < done; i++) line(b, i); b.stroke();
    flat.upTo = done;
  }
  const c = canvas.getContext('2d');
  c.drawImage(flat.back, 0, 0);
  if (!where) return;
  const i = where.seg * 8, ax = s[i] / 100, ay = s[i + 1] / 100;
  c.lineCap = 'round'; c.lineWidth = Math.max(1, 0.4 * sc); c.strokeStyle = '#c4b5fd';
  c.beginPath(); c.moveTo(X(ax), Y(ay)); c.lineTo(X(ax + (s[i + 2] / 100 - ax) * where.frac), Y(ay + (s[i + 3] / 100 - ay) * where.frac)); c.stroke();
  if (head) {
    c.beginPath(); c.arc(X(head[0]), Y(head[1]), 7 * k, 0, 7); c.fillStyle = '#d946ef'; c.fill();
    c.lineWidth = 2 * k; c.strokeStyle = '#f7f5ff'; c.stroke();
  }
}

// ---------- drawing loop ----------
let slow = 0;
const active = () => model && onScreen && !document.hidden && !$('model').classList.contains('hidden');
function wake() { if (!raf && active()) raf = requestAnimationFrame(frame); }
function frame(now) {
  raf = 0;
  if (!active()) return;
  const live = info.done === null && samples.length > 0;
  const gap = now - lastDraw;
  // 30 frames a second is plenty for a nozzle; turning the view gets every frame.
  if (dirty || (live && gap > 30)) {
    // Repeatedly slow while turning means this device can't do 3D comfortably.
    if (gl3d && gl3d.fast && mode === '3d') slow = gap > 350 && gap < 3000 ? slow + 1 : 0;
    lastDraw = now;
    dirty = false;
    draw(performance.now());
    if (slow >= 6) { slow = 0; setMode('layer', false); say('3D is too slow on this device, so this shows the current layer.'); }
  }
  if (live || dirty) raf = requestAnimationFrame(frame);
}
function draw(now) {
  let where = null, head = null;
  if (info.done === null) {
    const h = headNow(now);
    where = locate(h ? h.u : 0);
    if (!h) where.frac = 0.001;
    head = h && h.pos;
  } else if (info.done < model.points - 1) where = locate(info.done);
  const text = where ? `Layer ${where.layer} of ${model.layers}` : `${model.layers} layers, finished`;
  if (text !== shownLayer) $('model-layer').textContent = shownLayer = text;
  if (mode === '3d' && gl3d) gl3d.draw(where, head);
  else drawLayer($('model-flat'), where, head);
}

// ---------- page ----------
function say(text) {
  $('model-note').textContent = text;
  $('model-note').classList.toggle('hidden', !text);
}
function setMode(next, remember = true) {
  mode = next;
  if (remember) { localStorage.setItem('printcam-model-mode', next); if (model) say(''); }
  if (next === '3d' && !gl3d && model) {
    try {
      gl3d = new View3D($('model-3d'));
      gl3d.load(model, info.bed);
    } catch (e) {
      console.warn('3D view:', e);
      gl3d = null; mode = 'layer';
      say("This browser can't show 3D, so this shows the current layer.");
    }
  }
  $('model-3d').classList.toggle('hidden', mode !== '3d');
  $('model-flat').classList.toggle('hidden', mode !== 'layer');
  for (const id of ['model-move', 'model-reset']) $(id).classList.toggle('hidden', mode !== '3d');
  for (const b of $('model-modes').children) b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
  dirty = true;
  wake();
}
function hide() {
  $('model').classList.add('hidden');
  $('scene').classList.remove('with-model');
}

async function load({id, v}) {
  const mine = ++loading;
  say('Loading the model…');
  try {
    const r = await fetch(`/api/model/${id}?v=${v}`, {credentials: 'same-origin'});
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const m = parse(await r.arrayBuffer());
    if (mine !== loading || !info || info.id !== id || info.v !== v) return;
    m.id = `${id}.${v}`;
    model = m;
    walk = null; shownLayer = '';
    if (gl3d) gl3d.load(model, info.bed);
    say('');
    setMode(mode, false);
  } catch (e) {
    console.warn('3D model:', e);
    if (mine === loading) { loading++; model = null; say("The model didn't load. Trying again shortly."); }
  }
}

let wanted = 0;
export function allowModel(on) {
  if (on === allowed) return;
  allowed = on;
  setModel(latest);
}
export function setModel(next) {
  latest = next;
  if (!allowed) return hide();  // keep what's loaded, so switching back is instant
  const locked = Boolean(next) && next.state === 'locked';  // a player who hasn't guessed yet
  $('model').classList.toggle('locked', locked);
  if (locked) {
    info = null; model = null; wanted = 0; loading++; samples = [];
    say('');
    $('model-layer').textContent = shownLayer = '';
    $('model').classList.remove('hidden');
    $('scene').classList.add('with-model');
    return;
  }
  if (!next || next.state === 'hidden') { info = null; model = null; wanted = 0; return hide(); }
  const changed = !info || info.id !== next.id || (info.state === 'ready' && next.state === 'ready' && info.v !== next.v);
  info = next;
  $('model').classList.remove('hidden');
  $('scene').classList.add('with-model');
  if (changed) { samples = []; walk = null; model = null; wanted = 0; $('model-layer').textContent = shownLayer = ''; }
  if (next.state !== 'ready') {
    say(next.state === 'failed' ? "The 3D view couldn't be made for this print." : 'Preparing the 3D view. This takes a few seconds.');
  } else if (!model && (wanted !== next.id || $('model-note').textContent.startsWith("The model didn't"))) {
    wanted = next.id;
    load(next);
  }
  dirty = true;
  wake();
}
export function moveHead(m) {
  if (!info || m.m !== info.id || info.done !== null) return;
  const [x, y, z, u, out] = m.head, now = performance.now(), last = samples[samples.length - 1];
  // After a gap (hidden tab, lost connection) start fresh instead of racing through what was missed.
  if (last && now - last.t > 3000) samples = [];
  samples.push({t: now, p: [x, y, z], u, out});
  if (samples.length > 40) samples.shift();
  wake();
}

export function startModel() {
  for (const b of $('model-modes').children) b.addEventListener('click', () => setMode(b.dataset.mode));
  $('model-move').addEventListener('click', () => {
    moving = !moving;
    $('model-move').setAttribute('aria-pressed', String(moving));
    $('model-3d').classList.toggle('moving', moving);
  });
  $('model-reset').addEventListener('click', () => { if (gl3d) { gl3d.home(); wake(); } });
  const box = $('model-box'), fs = $('model-full');
  if (box.requestFullscreen) fs.addEventListener('click', () => (document.fullscreenElement ? document.exitFullscreen() : box.requestFullscreen()).catch(() => {}));
  else fs.classList.add('hidden');
  document.addEventListener('fullscreenchange', () => { fs.textContent = document.fullscreenElement === box ? 'Exit full screen' : 'Full screen'; });
  const c = $('model-3d');
  c.addEventListener('webglcontextlost', (e) => {
    e.preventDefault();
    gl3d = null;
    setMode('layer', false);
    say('The 3D view stopped on this device, so this shows the current layer. Reload the page for 3D.');
  });
  new ResizeObserver(() => { dirty = true; wake(); }).observe(box);
  new IntersectionObserver((e) => { onScreen = e[e.length - 1].isIntersecting; dirty = true; wake(); }).observe(box);
  document.addEventListener('visibilitychange', () => { dirty = true; wake(); });
  setMode(mode, false);
}
