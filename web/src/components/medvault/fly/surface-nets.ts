// Mesh maths on plain typed arrays (no three.js): Taubin smoothing (the structure meshes, mesh-layer.ts,
// and grown volumes) and the meshing of a grown volume's mask.
//
// A grown volume's mask (GET /api/measurements/{id}/mask.bin: uint8, 1 inside, over
// values.mask_bbox, x fastest) becomes a smooth closed triangle mesh in RAS world mm by naive
// surface nets, the dual of marching cubes: every 2×2×2 cell of voxel centres whose corners are
// mixed gets one vertex, at the mean of its edges' crossings (the edge midpoints, as the mask is
// binary); every voxel edge that crosses the boundary emits the quad of the four cells around it.
// No case tables, watertight by construction, about half marching cubes' vertex count. Then
// Taubin smoothing (volume-preserving) takes the voxel steps off.
//
// Geometry: voxel (i, j, k) of the mask is at LPS origin_lps + D · (spacing ⊙ (i, j, k)), with D
// the row-major direction matrix (columns = the voxel axes in LPS); RAS = (−x, −y, z) of LPS.
//
// Everything lives inside meshKernel(), which refers to nothing outside itself, so its source
// text also runs as a worker (measure-tools.ts starts one from a Blob: the static export has no
// worker bundling); the module exports the same functions for the main thread.

export type MaskBox = {
  start: number[]
  size: number[]
  origin_lps: number[]
  spacing: number[]
  direction: number[]
  order?: string
}

export type GrowMesh = { pos: Float32Array; idx: Uint32Array }

export const GROW_SMOOTH_ITERATIONS = 8

export function meshKernel() {
  /**
   * Taubin smoothing in place (λ 0.5, μ −0.53: shrink then inflate, so the volume stays; uniform
   * weights over the triangle edges). Vertices without neighbours stay put.
   */
  function taubin(pos: Float32Array, idx: Uint32Array, iterations: number, lam = 0.5, mu = -0.53) {
    const n = pos.length / 3
    if (!n || !iterations) return
    const deg = new Uint32Array(n)
    for (let t = 0; t < idx.length; t += 3) { deg[idx[t]] += 2; deg[idx[t + 1]] += 2; deg[idx[t + 2]] += 2 }
    const start = new Uint32Array(n + 1)
    for (let i = 0; i < n; i++) start[i + 1] = start[i] + deg[i]
    const adj = new Uint32Array(start[n])
    const fill = start.slice(0, n)
    for (let t = 0; t < idx.length; t += 3) {
      const a = idx[t], b = idx[t + 1], c = idx[t + 2]
      adj[fill[a]++] = b; adj[fill[a]++] = c
      adj[fill[b]++] = a; adj[fill[b]++] = c
      adj[fill[c]++] = a; adj[fill[c]++] = b
    }
    const tmp = new Float32Array(pos.length)
    for (let it = 0; it < iterations * 2; it++) {
      const f = it % 2 === 0 ? lam : mu
      for (let v = 0; v < n; v++) {
        const s = start[v], e = start[v + 1], o = v * 3
        if (e === s) { tmp[o] = pos[o]; tmp[o + 1] = pos[o + 1]; tmp[o + 2] = pos[o + 2]; continue }
        let x = 0, y = 0, z = 0
        for (let k = s; k < e; k++) { const u = adj[k] * 3; x += pos[u]; y += pos[u + 1]; z += pos[u + 2] }
        const inv = 1 / (e - s)
        tmp[o] = pos[o] + f * (x * inv - pos[o])
        tmp[o + 1] = pos[o + 1] + f * (y * inv - pos[o + 1])
        tmp[o + 2] = pos[o + 2] + f * (z * inv - pos[o + 2])
      }
      pos.set(tmp)
    }
  }

  /** the mask as a smoothed mesh, RAS mm (see the file comment) */
  function surfaceNets(mask: Uint8Array, box: MaskBox, smooth: number): GrowMesh {
    const sx = box.size[0], sy = box.size[1], sz = box.size[2]
    if (mask.length !== sx * sy * sz) throw new Error("the grown region's mask has the wrong size")
    // samples padded by one empty voxel on every side, so the surface closes
    const nx = sx + 2, ny = sy + 2, nz = sz + 2
    const inside = (i: number, j: number, k: number) =>
      i >= 1 && j >= 1 && k >= 1 && i <= sx && j <= sy && k <= sz && mask[(k - 1) * sx * sy + (j - 1) * sx + (i - 1)] !== 0
    // cells: (nx−1) × (ny−1) × (nz−1), cell (i, j, k) = the cube above sample (i, j, k)
    const cx = nx - 1, cy = ny - 1, cz = nz - 1
    const cellVert = new Int32Array(cx * cy * cz).fill(-1)
    const pos: number[] = []
    const E = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]
    const corner = new Uint8Array(8)
    for (let k = 0; k < cz; k++) for (let j = 0; j < cy; j++) for (let i = 0; i < cx; i++) {
      let n = 0
      for (let c = 0; c < 8; c++) { corner[c] = inside(i + (c & 1), j + ((c >> 1) & 1), k + ((c >> 2) & 1)) ? 1 : 0; n += corner[c] }
      if (n === 0 || n === 8) continue
      let x = 0, y = 0, z = 0, m = 0
      for (let q = 0; q < 12; q++) {
        const a = E[q][0], b = E[q][1]
        if (corner[a] === corner[b]) continue
        x += ((a & 1) + (b & 1)) / 2; y += (((a >> 1) & 1) + ((b >> 1) & 1)) / 2; z += (((a >> 2) & 1) + ((b >> 2) & 1)) / 2
        m++
      }
      cellVert[(k * cy + j) * cx + i] = pos.length / 3
      // back to mask voxel indices (the padding shifted them by one)
      pos.push(i + x / m - 1, j + y / m - 1, k + z / m - 1)
    }
    const idx: number[] = []
    const cell = (i: number, j: number, k: number) => cellVert[(k * cy + j) * cx + i]
    const quad = (a: number, b: number, c: number, d: number, flip: boolean) => {
      if (a < 0 || b < 0 || c < 0 || d < 0) return
      if (flip) idx.push(a, c, b, a, d, c)
      else idx.push(a, b, c, a, c, d)
    }
    // the edge from sample p to p + axis; the four cells around an x edge at (i, j, k) are
    // (i, j−1|j, k−1|k), and likewise for y and z
    for (let k = 1; k < nz - 1; k++) for (let j = 1; j < ny - 1; j++) for (let i = 0; i < nx - 1; i++) {
      const a = inside(i, j, k), b = inside(i + 1, j, k)
      if (a !== b) quad(cell(i, j - 1, k - 1), cell(i, j, k - 1), cell(i, j, k), cell(i, j - 1, k), a)
    }
    for (let k = 1; k < nz - 1; k++) for (let j = 0; j < ny - 1; j++) for (let i = 1; i < nx - 1; i++) {
      const a = inside(i, j, k), b = inside(i, j + 1, k)
      if (a !== b) quad(cell(i - 1, j, k - 1), cell(i - 1, j, k), cell(i, j, k), cell(i, j, k - 1), a)
    }
    for (let k = 0; k < nz - 1; k++) for (let j = 1; j < ny - 1; j++) for (let i = 1; i < nx - 1; i++) {
      const a = inside(i, j, k), b = inside(i, j, k + 1)
      if (a !== b) quad(cell(i - 1, j - 1, k), cell(i, j - 1, k), cell(i, j, k), cell(i - 1, j, k), a)
    }
    const P = new Float32Array(pos)
    const I = new Uint32Array(idx)
    taubin(P, I, smooth)
    // voxel index → LPS → RAS
    const o = box.origin_lps, s = box.spacing, D = box.direction
    for (let v = 0; v < P.length; v += 3) {
      const a = P[v] * s[0], b = P[v + 1] * s[1], c = P[v + 2] * s[2]
      const lx = o[0] + D[0] * a + D[1] * b + D[2] * c
      const ly = o[1] + D[3] * a + D[4] * b + D[5] * c
      const lz = o[2] + D[6] * a + D[7] * b + D[8] * c
      P[v] = -lx; P[v + 1] = -ly; P[v + 2] = lz
    }
    return { pos: P, idx: I }
  }

  return { taubin, surfaceNets }
}

const K = meshKernel()
export const taubin = K.taubin
export const surfaceNets = (mask: Uint8Array, box: MaskBox, smooth = GROW_SMOOTH_ITERATIONS) => K.surfaceNets(mask, box, smooth)

/** the source of a worker that meshes masks: message {id, mask, box, smooth} → {id, pos, idx} | {id, error} */
export const workerSource = () => `const K = (${meshKernel.toString()})();
self.onmessage = (e) => {
  const d = e.data
  try {
    const m = K.surfaceNets(d.mask, d.box, d.smooth)
    self.postMessage({ id: d.id, pos: m.pos, idx: m.idx }, [m.pos.buffer, m.idx.buffer])
  } catch (err) {
    self.postMessage({ id: d.id, error: String((err && err.message) || err) })
  }
}`
