// The scan in the Fly view: volume.nii.gz (parsed by NiiVue's NVImage loader, never rendered by
// NiiVue) → one Data3DTexture (R16F, normalised 0..1), ray marched in a shader, plus the slice
// plane material that samples the same texture. One texture on the GPU for every viewport.
//
// Spaces:
//  - voxel (i, j, k) of the NIfTI file; hdr.affine maps voxel → RAS mm (= three.js world).
//  - texture coords t ∈ [0, 1]³ of the (maybe downsampled) grid: voxel centre of out voxel i' is
//    at t = (i' + 0.5) / n'. texToWorld = affine · S(strides) · T((s − 1) / 2) · T(−0.5) · S(n').
//    The ray march works in t space (cheap box test), with step lengths and opacity in mm.
//  - cut planes (ClipPlane, LPS) are converted to t space: world n·x > d ⇔ (Mᵀn)·t > d − n·m₀.
//
// Fit: each axis ≤ MAX_3D_TEXTURE_SIZE and the texture ≤ 256 MB (2 bytes per voxel). Too big →
// box-average by an integer stride on the finest-spaced axis first (keeps the voxels as cubic as
// possible), until it fits; logged once to the console ("[fly] volume …").

import * as THREE from "three"
import { lpsToRas, type ClipPlane } from "./state"

export const TEXTURE_BUDGET = 256 * 1024 * 1024
/** the scan's default look: 1 = surfaces only (uniform tissue clear), 0 = solid (the old look) */
export const SURFACE_DEFAULT = 0 // solid: from outside, the scan looks like the 3D view's render
const BYTES = 2 // R16F

/** the parts of an NVImage this reads */
export type NiftiLike = {
  hdr?: { dims: number[]; pixDims: number[]; affine: number[][]; scl_slope?: number; scl_inter?: number; datatypeCode?: number } | null
  img?: ArrayLike<number> | null
  global_min?: number; global_max?: number; cal_min?: number; cal_max?: number; robust_min?: number; robust_max?: number
}

export type PreparedVolume = {
  dims: [number, number, number]
  srcDims: [number, number, number]
  strides: [number, number, number]
  /** voxel size of the texture grid, mm */
  voxelMM: [number, number, number]
  /** half floats, x fastest (emptied once uploaded, see releaseCpuCopies) */
  data: Uint16Array
  /** texture coords → RAS world mm */
  texToWorld: THREE.Matrix4
  /** real (calibrated) values that map to 0 and 1 in the texture */
  lo: number
  hi: number
  /** the auto window (MR): calibrated cal_min / cal_max of NiiVue's robust range */
  auto: { min: number; max: number }
  /** the source file's voxel → RAS affine (a structure map must be on the same grid) */
  srcAffine: number[][]
  bytes: number
  log: string
}

/** strides so every axis fits maxTex and the voxel count fits the budget */
export function fitStrides(dims: [number, number, number], spacing: [number, number, number], maxTex: number, budget = TEXTURE_BUDGET): [number, number, number] {
  const s: [number, number, number] = [1, 1, 1]
  const out = () => dims.map((d, i) => Math.ceil(d / s[i])) as [number, number, number]
  for (let i = 0; i < 3; i++) while (Math.ceil(dims[i] / s[i]) > maxTex) s[i]++
  let guard = 0
  while (out().reduce((a, b) => a * b, 1) * BYTES > budget && guard++ < 1000) {
    // the axis whose (strided) voxels are finest; ties → the one with the most voxels
    let best = 0
    for (let i = 1; i < 3; i++) {
      const a = spacing[i] * s[i], b = spacing[best] * s[best]
      if (a < b - 1e-6 || (Math.abs(a - b) <= 1e-6 && out()[i] > out()[best])) best = i
    }
    s[best]++
  }
  return s
}

const tick = () => new Promise<void>((r) => setTimeout(r, 0))

/** NVImage → texture data (async: yields every few slices so the page stays responsive) */
export async function prepareVolume(v: NiftiLike, maxTex: number, isCT: boolean, budget = TEXTURE_BUDGET): Promise<PreparedVolume> {
  const t0 = performance.now()
  const hdr = v.hdr, img = v.img
  if (!hdr || !img) throw new Error("the scan could not be read")
  const src: [number, number, number] = [hdr.dims[1], hdr.dims[2], Math.max(1, hdr.dims[3] || 1)]
  const sp: [number, number, number] = [Math.abs(hdr.pixDims[1]) || 1, Math.abs(hdr.pixDims[2]) || 1, Math.abs(hdr.pixDims[3]) || 1]
  const slope = hdr.scl_slope && Number.isFinite(hdr.scl_slope) ? hdr.scl_slope : 1
  const inter = hdr.scl_inter && Number.isFinite(hdr.scl_inter) ? hdr.scl_inter : 0
  const strides = fitStrides(src, sp, maxTex, budget)
  const dims = src.map((d, i) => Math.ceil(d / strides[i])) as [number, number, number]

  // the normalisation range (calibrated units): CT −1024..3071 HU (within the data), MR its range
  let gmin = v.global_min, gmax = v.global_max
  if (gmin == null || gmax == null || !Number.isFinite(gmin) || !Number.isFinite(gmax)) {
    gmin = Infinity; gmax = -Infinity
    const n = src[0] * src[1] * src[2]
    for (let i = 0; i < n; i += 7) { const x = img[i] * slope + inter; if (x < gmin) gmin = x; if (x > gmax) gmax = x }
  }
  let lo = gmin, hi = gmax
  if (isCT) { lo = Math.max(gmin, -1024); hi = Math.min(Math.max(gmax, lo + 1), 3071) }
  if (!(hi > lo)) hi = lo + 1
  // raw → normalised: (raw·slope + inter − lo) / (hi − lo)
  const k = slope / (hi - lo), c = (inter - lo) / (hi - lo)

  const [nx, ny, nz] = dims, [sx, sy, sz] = strides, [X, Y, Z] = src
  const out = new Uint16Array(nx * ny * nz)
  const toHalf = THREE.DataUtils.toHalfFloat
  const XY = X * Y
  let o = 0
  if (sx === 1 && sy === 1 && sz === 1) {
    for (let z = 0; z < Z; z++) {
      const base = z * XY
      for (let i = 0; i < XY; i++) {
        const q = img[base + i] * k + c
        out[o++] = toHalf(q < 0 ? 0 : q > 1 ? 1 : q)
      }
      if ((z & 31) === 31) await tick()
    }
  } else {
    for (let z = 0; z < nz; z++) {
      const z0 = z * sz, z1 = Math.min(Z, z0 + sz)
      for (let y = 0; y < ny; y++) {
        const y0 = y * sy, y1 = Math.min(Y, y0 + sy)
        for (let x = 0; x < nx; x++) {
          const x0 = x * sx, x1 = Math.min(X, x0 + sx)
          let sum = 0, cnt = 0
          for (let zz = z0; zz < z1; zz++) for (let yy = y0; yy < y1; yy++) {
            const row = zz * XY + yy * X
            for (let xx = x0; xx < x1; xx++) { sum += img[row + xx]; cnt++ }
          }
          const q = (sum / cnt) * k + c
          out[o++] = toHalf(q < 0 ? 0 : q > 1 ? 1 : q)
        }
      }
      if ((z & 7) === 7) await tick()
    }
  }

  // texture → world: affine · (voxel of the source grid). Out voxel i' covers source voxels
  // s·i' .. s·i' + s − 1, centre s·i' + (s − 1)/2; t = (i' + 0.5)/n' ⇒ i' = t·n' − 0.5.
  const A = hdr.affine
  const aff = new THREE.Matrix4().set(
    A[0][0], A[0][1], A[0][2], A[0][3],
    A[1][0], A[1][1], A[1][2], A[1][3],
    A[2][0], A[2][1], A[2][2], A[2][3],
    0, 0, 0, 1)
  const srcVox = new THREE.Matrix4().set(
    sx * nx, 0, 0, -0.5 * sx + (sx - 1) / 2,
    0, sy * ny, 0, -0.5 * sy + (sy - 1) / 2,
    0, 0, sz * nz, -0.5 * sz + (sz - 1) / 2,
    0, 0, 0, 1)
  const texToWorld = aff.clone().multiply(srcVox)
  const bytes = out.byteLength
  const ms = Math.round(performance.now() - t0)
  const mb = (b: number) => `${Math.round(b / 1048576)} MB`
  const srcBytes = X * Y * Z * BYTES
  const down = strides.some((s) => s > 1)
  const log = `[fly] volume ${X}×${Y}×${Z} → ${nx}×${ny}×${nz} R16F (${mb(bytes)}; ` +
    (down ? `downsampled, strides ${strides.join("×")}, because ${srcBytes > budget ? `${mb(srcBytes)} > ${mb(budget)} budget` : ""}` +
      `${dims.some((d, i) => src[i] > maxTex) ? ` an axis > MAX_3D_TEXTURE_SIZE ${maxTex}` : ""}` : `full resolution, MAX_3D_TEXTURE_SIZE ${maxTex}`) +
    `) in ${ms} ms`
  const auto = { min: v.cal_min ?? lo, max: v.cal_max ?? hi }
  return {
    dims, srcDims: src, strides, voxelMM: [sp[0] * sx, sp[1] * sy, sp[2] * sz], data: out, texToWorld,
    lo, hi, auto, srcAffine: A.map((r) => [...r]), bytes, log,
  }
}

/**
 * Label ids on the texture grid, remapped to a dense index (0 = background, 1..N = the ids in
 * `ids`, ascending), so even SynthSeg's ids up to 2035 fit R8UI; R16UI only past 255 labels.
 */
export type PreparedLabels = { data: Uint8Array | Uint16Array; ids: number[] }

/**
 * A structure map (labels.nii.gz / synthseg-labels.nii.gz, on the scan's own grid) → dense
 * label indices on the texture grid (nearest: the source voxel at each block's centre). null
 * when the map is not on the scan's grid (then Show only can't mask the scan; the meshes still
 * follow it). Two passes over the sampled voxels (find the ids, then write), no big temporary.
 */
export async function prepareLabels(v: NiftiLike, p: PreparedVolume): Promise<PreparedLabels | null> {
  const hdr = v.hdr, img = v.img
  if (!hdr || !img) return null
  const d = [hdr.dims[1], hdr.dims[2], Math.max(1, hdr.dims[3] || 1)]
  if (d.some((x, i) => x !== p.srcDims[i])) return null
  const A = hdr.affine, B = p.srcAffine
  for (let r = 0; r < 3; r++) for (let c = 0; c < 4; c++) {
    if (Math.abs(A[r][c] - B[r][c]) > (c === 3 ? 0.01 : 1e-3 * Math.max(1, Math.abs(B[r][c])))) return null
  }
  const [nx, ny, nz] = p.dims, [sx, sy, sz] = p.strides, [X, Y] = p.srcDims
  const ox = Math.floor((sx - 1) / 2), oy = Math.floor((sy - 1) / 2), oz = Math.floor((sz - 1) / 2)
  const idAt = (x: number, y: number, z: number) => {
    const zz = Math.min(p.srcDims[2] - 1, z * sz + oz), yy = Math.min(Y - 1, y * sy + oy), xx = Math.min(X - 1, x * sx + ox)
    const q = Math.round(img[zz * X * Y + yy * X + xx])
    return q < 0 ? 0 : q > 65535 ? 65535 : q
  }
  const seen = new Uint8Array(65536)
  for (let z = 0; z < nz; z++) {
    for (let y = 0; y < ny; y++) for (let x = 0; x < nx; x++) seen[idAt(x, y, z)] = 1
    if ((z & 31) === 31) await tick()
  }
  seen[0] = 0
  const ids: number[] = []
  const dense = new Uint16Array(65536)
  for (let id = 1; id < 65536; id++) if (seen[id]) { ids.push(id); dense[id] = ids.length }
  const out = ids.length <= 255 ? new Uint8Array(nx * ny * nz) : new Uint16Array(nx * ny * nz)
  let o = 0
  for (let z = 0; z < nz; z++) {
    for (let y = 0; y < ny; y++) for (let x = 0; x < nx; x++) out[o++] = dense[idAt(x, y, z)]
    if ((z & 31) === 31) await tick()
  }
  return { data: out, ids }
}

// ---------------------------------------------------------------------------------------------
// shaders
// ---------------------------------------------------------------------------------------------

const COMMON = /* glsl */ `
precision highp float;
precision highp sampler3D;
precision highp usampler3D;
uniform sampler3D uVol;
uniform highp usampler3D uLab;
uniform sampler2D uVis;
uniform bool uMask;
uniform float uVisW;
/** Show only: 1 = kept, 0 = hidden, between = faded (the structure map's label at p) */
float keep(vec3 p) {
  if (!uMask) return 1.0;
  uint id = texture(uLab, p).r;
  if (float(id) >= uVisW) return 0.0;
  return texelFetch(uVis, ivec2(int(id), 0), 0).r;
}
uniform float uLo;
uniform float uHi;
uniform vec4 uClip[6];
uniform int uNClip;
bool cutAway(vec3 p) {
  if (uNClip == 0) return false;
  for (int i = 0; i < 6; i++) {
    if (i >= uNClip) break;
    if (dot(uClip[i].xyz, p) <= uClip[i].w) return false;
  }
  return true;
}
float win(float v) { return clamp((v - uLo) / max(uHi - uLo, 1e-6), 0.0, 1.0); }
`

const VOL_VERT = /* glsl */ `
varying vec3 vTex;
void main() {
  vTex = position;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`

const VOL_FRAG = /* glsl */ `
${COMMON}
uniform sampler2D uDepth;
uniform bool uHasDepth;
uniform vec2 uBuf;
uniform vec4 uVP;
uniform mat4 uClipToTex;
uniform vec3 uCamTex;
uniform vec3 uDirTex;
uniform bool uOrtho;
uniform vec3 uDims;
uniform mat3 uTexToWorld3;
uniform mat3 uNormalM;
uniform float uOpacity;
uniform float uStep;
uniform int uPick; // 1: the hit in texture space (float target); 2: its distance from the eye, packed in RGBA8
uniform float uPickRange;
uniform float uSurfGapMM;
uniform float uSurface;
uniform float uNearMM;
uniform float uNearCut;
uniform vec3 uLight; // world direction towards the key light (above-left of the camera)
varying vec3 vTex;

vec2 hitBox(vec3 o, vec3 d) {
  vec3 dd = vec3(abs(d.x) < 1e-9 ? 1e-9 : d.x, abs(d.y) < 1e-9 ? 1e-9 : d.y, abs(d.z) < 1e-9 ? 1e-9 : d.z);
  vec3 inv = 1.0 / dd;
  vec3 a = -o * inv, b = (vec3(1.0) - o) * inv;
  vec3 mn = min(a, b), mx = max(a, b);
  return vec2(max(max(mn.x, mn.y), mn.z), min(min(mx.x, mx.y), mx.z));
}

void main() {
  vec3 o; vec3 d;
  if (uOrtho) { d = normalize(uDirTex); o = vTex - d * 8.0; }
  else { o = uCamTex; d = normalize(vTex - uCamTex); }
  vec2 hb = hitBox(o, d);
  float t0 = max(hb.x, 0.0), t1 = hb.y;
  if (uHasDepth) {
    float z = texture(uDepth, gl_FragCoord.xy / uBuf).r;
    if (z < 1.0) {
      vec2 ndc = (gl_FragCoord.xy - uVP.xy) / uVP.zw * 2.0 - 1.0;
      vec4 p = uClipToTex * vec4(ndc, z * 2.0 - 1.0, 1.0);
      // stop a little before a structure's surface: the smoothed mesh and the voxels it was made
      // from differ by up to about a voxel, and that thin shell of scan would speckle the surface
      t1 = min(t1, dot(p.xyz / p.w - o, d) - uSurfGapMM / length(uTexToWorld3 * d));
    }
  }
  if (t1 <= t0) discard;
  float stepT = uStep / max(max(abs(d.x) * uDims.x, abs(d.y) * uDims.y), abs(d.z) * uDims.z);
  float mmPerT = length(uTexToWorld3 * d);
  float stepMM = stepT * mmPerT;
  vec3 dirW = normalize(uTexToWorld3 * d);
  vec3 e = 2.0 / uDims;
  vec4 acc = vec4(0.0);
  // jitter the start (no wood-grain rings when close)
  float tt = t0 + stepT * fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453);
  vec3 hit = vec3(-1.0);
  for (int i = 0; i < 4096; i++) {
    if (tt > t1) break;
    vec3 p = o + d * tt;
    tt += stepT;
    if (cutAway(p)) continue;
    float x = win(texture(uVol, p).r);
    float a = smoothstep(0.05, 0.6, x) * uOpacity * keep(p);
    // fade in over the first uNearMM from the eye (after "Clear in front", uNearCut mm, cut away):
    // tissue right at the camera doesn't wall it off
    if (!uOrtho) a *= smoothstep(uNearCut, uNearCut + uNearMM, tt * mmPerT);
    if (a < 0.0005) continue;
    vec3 g = vec3(
      texture(uVol, p + vec3(e.x, 0.0, 0.0)).r - texture(uVol, p - vec3(e.x, 0.0, 0.0)).r,
      texture(uVol, p + vec3(0.0, e.y, 0.0)).r - texture(uVol, p - vec3(0.0, e.y, 0.0)).r,
      texture(uVol, p + vec3(0.0, 0.0, e.z)).r - texture(uVol, p - vec3(0.0, 0.0, e.z)).r) * uDims;
    vec3 n = uNormalM * g;
    float ln = length(n);
    // "Surface": weight by the edge strength (windowed intensity change per mm), so the inside of
    // a uniform tissue goes clear and its boundaries stay; uSurface 0 = the solid look
    // (the gradient taps are 2 voxels apart, which also averages away most of the scan's noise;
    // thresholds: grey/white matter and fold contrast stays faint, strong boundaries such as
    // CSF / tissue, bone or air, ≳ 0.3 / mm, stay solid; squared so the fade-out is steep)
    float edge = smoothstep(0.12, 0.6, 0.25 * ln / max(uHi - uLo, 1e-6));
    // slider: cubic, so most of its travel stays readable from inside; edges a little denser
    // than in the solid look so boundaries read as walls
    float solid = pow(1.0 - uSurface, 3.0);
    a *= mix(mix(0.01, 1.6, edge * edge), 1.0, solid);
    if (a < 0.0005) continue;
    a = 1.0 - pow(1.0 - min(a, 0.999), stepMM);
    // lit like a surface: the normal faces out of the tissue (against the gradient), turned
    // towards the eye; diffuse from the key light plus a little shine, as in the 3D view's render
    float shade = 0.8;
    if (ln > 1e-4) {
      vec3 nn = -n / ln;
      if (dot(nn, dirW) > 0.0) nn = -nn;
      float diff = max(dot(nn, uLight), 0.0);
      float spec = pow(max(dot(reflect(-uLight, nn), -dirW), 0.0), 24.0);
      shade = 0.3 + 0.85 * diff + 0.35 * spec;
    }
    acc.rgb += (1.0 - acc.a) * a * vec3(min(x * shade * 1.15, 1.0));
    acc.a += (1.0 - acc.a) * a;
    if (uPick > 0 && acc.a > 0.3) { hit = p; break; }
    if (acc.a > 0.97) break;
  }
  if (uPick == 1) { gl_FragColor = hit.x < -0.5 ? vec4(0.0) : vec4(hit, 1.0); return; }
  if (uPick == 2) {
    if (hit.x < -0.5) { gl_FragColor = vec4(0.0); return; }
    // 24 bits of distance (world mm / uPickRange) in RGB, A = hit
    float q = floor(clamp(length(uTexToWorld3 * (hit - o)) / uPickRange, 0.0, 1.0) * 16777215.0);
    float r = floor(q / 65536.0), g = floor((q - r * 65536.0) / 256.0), b = q - r * 65536.0 - g * 256.0;
    gl_FragColor = vec4(r / 255.0, g / 255.0, b / 255.0, 1.0);
    return;
  }
  gl_FragColor = acc;
}
`

const SLICE_VERT = /* glsl */ `
varying vec3 vWorld;
void main() {
  vec4 w = modelMatrix * vec4(position, 1.0);
  vWorld = w.xyz;
  gl_Position = projectionMatrix * viewMatrix * w;
}
`

const SLICE_FRAG = /* glsl */ `
${COMMON}
uniform mat4 uWorldToTex;
uniform float uAlpha;
uniform bool uCutout;
varying vec3 vWorld;
void main() {
  vec3 p = (uWorldToTex * vec4(vWorld, 1.0)).xyz;
  if (any(lessThan(p, vec3(0.0))) || any(greaterThan(p, vec3(1.0)))) discard;
  if (cutAway(p)) discard;
  float g = win(texture(uVol, p).r) * keep(p);
  // in 3D, air and the parts Show only strips are see-through (else they'd be black walls)
  if (uCutout && g < 0.03) discard;
  gl_FragColor = vec4(vec3(g), uAlpha);
}
`

/** The scan on the GPU: the texture, the ray-march box and the slice material factory. */
export class VolumeRender {
  readonly texture: THREE.Data3DTexture
  readonly box: THREE.Mesh
  readonly texToWorld: THREE.Matrix4
  readonly worldToTex: THREE.Matrix4
  readonly worldBox: THREE.Box3
  readonly prepared: PreparedVolume
  /** shared by the ray-march and slice materials (window, cut, texture) */
  readonly shared: Record<string, THREE.IUniform>
  readonly material: THREE.ShaderMaterial
  private sliceMats: THREE.ShaderMaterial[] = []
  private labTex: THREE.Data3DTexture
  private visTex: THREE.DataTexture
  private labels: PreparedLabels | null = null
  private window = { center: 0.5, width: 1 }

  constructor(p: PreparedVolume) {
    this.prepared = p
    const t = new THREE.Data3DTexture(p.data, p.dims[0], p.dims[1], p.dims[2])
    t.type = THREE.HalfFloatType
    t.format = THREE.RedFormat
    t.minFilter = THREE.LinearFilter
    t.magFilter = THREE.LinearFilter
    t.wrapS = t.wrapT = t.wrapR = THREE.ClampToEdgeWrapping
    t.unpackAlignment = 1
    t.generateMipmaps = false
    t.needsUpdate = true
    this.texture = t
    this.texToWorld = p.texToWorld.clone()
    this.worldToTex = p.texToWorld.clone().invert()
    this.worldBox = new THREE.Box3()
    for (let i = 0; i < 8; i++) this.worldBox.expandByPoint(new THREE.Vector3(i & 1, (i >> 1) & 1, (i >> 2) & 1).applyMatrix4(this.texToWorld))
    const clip: THREE.Vector4[] = Array.from({ length: 6 }, () => new THREE.Vector4())
    // placeholders until a structure map is set (an integer texture must be bound to usampler3D)
    const lab = new THREE.Data3DTexture(new Uint8Array(1), 1, 1, 1)
    lab.format = THREE.RedIntegerFormat; lab.type = THREE.UnsignedByteType; lab.internalFormat = "R8UI"
    lab.minFilter = lab.magFilter = THREE.NearestFilter; lab.generateMipmaps = false; lab.needsUpdate = true
    const vis = new THREE.DataTexture(new Uint8Array([255]), 1, 1, THREE.RedFormat, THREE.UnsignedByteType)
    vis.minFilter = vis.magFilter = THREE.NearestFilter; vis.needsUpdate = true
    this.labTex = lab
    this.visTex = vis
    this.shared = {
      uVol: { value: t }, uLo: { value: 0 }, uHi: { value: 1 }, uClip: { value: clip }, uNClip: { value: 0 },
      uLab: { value: lab }, uVis: { value: vis }, uMask: { value: false }, uVisW: { value: 1 },
    }
    const tw3 = new THREE.Matrix3().setFromMatrix4(this.texToWorld)
    this.material = new THREE.ShaderMaterial({
      vertexShader: VOL_VERT, fragmentShader: VOL_FRAG,
      uniforms: {
        ...this.shared,
        uDepth: { value: null }, uHasDepth: { value: false }, uBuf: { value: new THREE.Vector2(1, 1) },
        uVP: { value: new THREE.Vector4(0, 0, 1, 1) }, uClipToTex: { value: new THREE.Matrix4() },
        uCamTex: { value: new THREE.Vector3() }, uDirTex: { value: new THREE.Vector3(0, 0, 1) }, uOrtho: { value: false },
        uDims: { value: new THREE.Vector3(...p.dims) }, uTexToWorld3: { value: tw3 },
        uNormalM: { value: tw3.clone().invert().transpose() }, uOpacity: { value: 0.15 }, uStep: { value: 0.8 }, uPick: { value: 0 }, uPickRange: { value: 4096 }, uSurfGapMM: { value: 1.5 }, uSurface: { value: SURFACE_DEFAULT }, uNearMM: { value: 8 }, uNearCut: { value: 0 }, uLight: { value: new THREE.Vector3(0, 0, 1) },
      },
      side: THREE.BackSide, transparent: true, depthTest: false, depthWrite: false,
      blending: THREE.CustomBlending, blendSrc: THREE.OneFactor, blendDst: THREE.OneMinusSrcAlphaFactor,
      blendSrcAlpha: THREE.OneFactor, blendDstAlpha: THREE.OneMinusSrcAlphaFactor,
    })
    const geo = new THREE.BoxGeometry(1, 1, 1).translate(0.5, 0.5, 0.5)
    this.box = new THREE.Mesh(geo, this.material)
    this.box.matrixAutoUpdate = false
    this.box.matrix.copy(this.texToWorld)
    this.box.matrixWorldNeedsUpdate = true
    this.box.frustumCulled = false
    this.box.name = "volume"
  }

  /** the structure map on the texture grid (null = none: Show only can't mask the scan) */
  setLabels(l: PreparedLabels | null) {
    this.labels = l
    this.labTex.dispose()
    const d = this.prepared.dims
    const t = l ? new THREE.Data3DTexture(l.data, d[0], d[1], d[2]) : new THREE.Data3DTexture(new Uint8Array(1), 1, 1, 1)
    const wide = l && l.data instanceof Uint16Array
    t.format = THREE.RedIntegerFormat
    t.type = wide ? THREE.UnsignedShortType : THREE.UnsignedByteType
    t.internalFormat = wide ? "R16UI" : "R8UI"
    t.minFilter = t.magFilter = THREE.NearestFilter
    t.generateMipmaps = false
    t.unpackAlignment = 1
    t.needsUpdate = true
    this.labTex = t
    this.shared.uLab.value = t
    this.setVisibility(null)
  }
  get hasLabels() { return !!this.labels }

  /**
   * After the textures are on the GPU (renderer.initTexture), drop the JS copies: three.js keeps
   * texture.image.data and we kept prepared.data / the label array — 85–150 MB + labels of heap
   * for nothing (nothing re-uploads them: a lost context rebuilds the whole view).
   */
  /** upload both textures now, then drop the JS copies */
  upload(renderer: THREE.WebGLRenderer) {
    renderer.initTexture(this.texture)
    renderer.initTexture(this.labTex)
    this.releaseCpuCopies()
  }

  releaseCpuCopies() {
    const drop = (t: THREE.Data3DTexture) => { (t.image as { data: unknown }).data = null }
    drop(this.texture)
    this.prepared.data = new Uint16Array(0)
    if (this.labels) { drop(this.labTex); this.labels.data = new Uint8Array(0) }
  }

  /** Show only on the scan: kept ids (null = all), the rest hidden or (fade) see-through */
  setVisibility(only: Iterable<number> | null, gain = 0) {
    const l = this.labels
    if (!l || !only) { this.shared.uMask.value = false; return }
    const w = l.ids.length + 1
    const a = new Uint8Array(w)
    const g = Math.round(Math.max(0, Math.min(1, gain)) * 255)
    a.fill(g) // index 0, the background outside every structure, counts as left out
    const keepIds = new Set(only)
    l.ids.forEach((id, k) => { if (keepIds.has(id)) a[k + 1] = 255 })
    this.visTex.dispose()
    const t = new THREE.DataTexture(a, w, 1, THREE.RedFormat, THREE.UnsignedByteType)
    t.minFilter = t.magFilter = THREE.NearestFilter
    t.unpackAlignment = 1
    t.needsUpdate = true
    this.visTex = t
    this.shared.uVis.value = t
    this.shared.uVisW.value = w
    this.shared.uMask.value = true
  }

  /** display window in calibrated units (HU on CT) */
  setWindow(center: number, width: number) {
    this.window = { center, width }
    const { lo, hi } = this.prepared
    const w = Math.max(width, 1e-6)
    this.shared.uLo.value = (center - w / 2 - lo) / (hi - lo)
    this.shared.uHi.value = (center + w / 2 - lo) / (hi - lo)
  }
  getWindow() { return { ...this.window } }

  /** 0..1 (the slider); stored as opacity per mm */
  setOpacity(f: number) { this.material.uniforms.uOpacity.value = 0.6 * f * f }
  /** 0 = solid (opacity from brightness only) .. 1 = surfaces (weighted by edge strength) */
  /** cut away the scan nearer the camera than mm (0 = off) */
  setNearCut(mm: number) { this.material.uniforms.uNearCut.value = Math.max(0, mm) }
  setSurface(f: number) { this.material.uniforms.uSurface.value = Math.max(0, Math.min(1, f)) }
  /** ray step in voxels (0.5 = fine, 1.5 = coarse) */
  setStep(voxels: number) { this.material.uniforms.uStep.value = voxels }

  /** cut planes (LPS) → texture space */
  setClip(planes: ClipPlane[]) {
    const arr = this.shared.uClip.value as THREE.Vector4[]
    const M = this.texToWorld
    const m0 = new THREE.Vector3().setFromMatrixPosition(M)
    const lin = new THREE.Matrix3().setFromMatrix4(M).transpose()
    const n = Math.min(6, planes.length)
    for (let i = 0; i < n; i++) {
      const nw = lpsToRas(planes[i].normal_lps)
      const nt = nw.clone().applyMatrix3(lin)
      arr[i].set(nt.x, nt.y, nt.z, planes[i].offset_mm - nw.dot(m0))
    }
    this.shared.uNClip.value = n
  }

  /** per viewport, before the volume pass */
  prepareCamera(camera: THREE.Camera, vp: THREE.Vector4, buf: THREE.Vector2, depth: THREE.Texture | null) {
    const u = this.material.uniforms
    camera.updateMatrixWorld()
    const camWorld = new THREE.Vector3().setFromMatrixPosition(camera.matrixWorld)
    u.uCamTex.value.copy(camWorld.applyMatrix4(this.worldToTex))
    const dirW = new THREE.Vector3(0, 0, -1).transformDirection(camera.matrixWorld)
    u.uLight.value.set(-0.35, 0.45, 1).normalize().transformDirection(camera.matrixWorld)
    // a direction maps with the linear part only
    const lin = new THREE.Matrix3().setFromMatrix4(this.worldToTex)
    u.uDirTex.value.copy(dirW.applyMatrix3(lin))
    u.uOrtho.value = (camera as THREE.OrthographicCamera).isOrthographicCamera === true
    const mvp = new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse).multiply(this.texToWorld)
    u.uClipToTex.value.copy(mvp).invert()
    u.uVP.value.copy(vp)
    u.uBuf.value.copy(buf)
    u.uDepth.value = depth
    u.uHasDepth.value = !!depth
  }

  /** pick mode: false = off, true = the hit in texture space (float target), "packed" = its
   * distance from the eye packed in RGBA8 (no renderable float format) */
  setPick(on: boolean | "packed") {
    this.material.uniforms.uPick.value = on === "packed" ? 2 : on ? 1 : 0
    this.material.blending = on ? THREE.NoBlending : THREE.CustomBlending
    this.material.needsUpdate = true
  }

  /** a material drawing the scan on a plane (slice view / slice planes in 3D); shares window + cut */
  sliceMaterial(depthWrite: boolean): THREE.ShaderMaterial {
    const m = new THREE.ShaderMaterial({
      vertexShader: SLICE_VERT, fragmentShader: SLICE_FRAG,
      // the 3D copy (depthWrite) is a cut-out; the slice viewport's copy is a plain image
      uniforms: { ...this.shared, uWorldToTex: { value: this.worldToTex }, uAlpha: { value: 1 }, uCutout: { value: depthWrite } },
      side: THREE.DoubleSide, depthWrite, transparent: false,
    })
    this.sliceMats.push(m)
    return m
  }

  dispose() {
    this.texture.dispose()
    this.labTex.dispose()
    this.visTex.dispose()
    this.box.geometry.dispose()
    this.material.dispose()
    for (const m of this.sliceMats) m.dispose()
  }
}
