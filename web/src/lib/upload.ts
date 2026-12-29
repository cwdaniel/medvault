// Folder upload for the Import dialog: pick a folder in the browser (a CD drive, a USB stick,
// any folder), send its scan files to MedVault one at a time, then start the normal import.
// Which files are sent follows the importer's own rules (GET /api/uploads/rules), so the CD's
// viewer program and autorun files stay behind and nothing the importer would read is dropped.
import { api, enc, post, request } from "./api"

export type UploadRules = { skip_ext: string[]; skip_names: string[]; skip_dirs: string[]; min_bytes: number }

const PARALLEL = 4

/** the path inside the picked folder: "CD_2026/DICOM/IM1" -> "DICOM/IM1" */
const innerPath = (f: File) => (f.webkitRelativePath || f.name).split("/").slice(1).join("/") || f.name

/** Mirrors importer.candidate_files on webkitRelativePath (first segment = the picked folder). */
export function filterFiles(files: File[], rules: UploadRules): File[] {
  const ext = new Set(rules.skip_ext), names = new Set(rules.skip_names), dirs = new Set(rules.skip_dirs)
  return files.filter((f) => {
    const parts = (f.webkitRelativePath || f.name).split("/")
    const name = parts[parts.length - 1].toLowerCase()
    if (parts.slice(1, -1).some((d) => dirs.has(d.toLowerCase()))) return false
    if (names.has(name)) return false
    const dot = name.lastIndexOf(".")
    if (dot >= 0 && ext.has(name.slice(dot))) return false
    return f.size >= rules.min_bytes
  })
}

async function putFile(id: string, f: File, signal: AbortSignal) {
  const r = await request(`/api/uploads/${id}/files?path=${enc(innerPath(f))}`,
    { method: "PUT", body: f, headers: { "Content-Type": "application/octet-stream" }, signal })
  if (!r.ok) {
    const j = await r.json().catch(() => ({}))
    throw new Error(j.detail || j.error || r.statusText || `HTTP ${r.status}`)
  }
}

/** Upload `files` as one batch and start its import. Each file gets one retry; on cancel or a
 *  second failure every upload in flight is stopped, the batch is deleted, and the error says
 *  how far it got. */
export async function uploadFolder(files: File[], opts: {
  label: string; autoAnalyze: boolean; signal: AbortSignal; onProgress: (done: number, total: number) => void
}): Promise<{ job: number }> {
  const { id } = await post<{ id: string }>("/api/uploads", {})
  const stop = new AbortController()                 // stops all workers: cancel or a failure
  const onCancel = () => stop.abort()
  opts.signal.addEventListener("abort", onCancel)
  const total = files.length
  let next = 0, done = 0
  let failure: Error | null = null
  opts.onProgress(0, total)
  const worker = async () => {
    while (next < total && !stop.signal.aborted) {
      const f = files[next++]
      try {
        try { await putFile(id, f, stop.signal) }
        catch {
          if (stop.signal.aborted) return
          await putFile(id, f, stop.signal)          // one retry; a second failure stops the upload
        }
        opts.onProgress(++done, total)
      } catch (e) {
        if (!stop.signal.aborted) { failure = e as Error; stop.abort() }
        return
      }
    }
  }
  try {
    await Promise.all(Array.from({ length: Math.min(PARALLEL, total) }, worker))   // workers never reject
    if (!stop.signal.aborted)
      return await post<{ job: number }>(`/api/uploads/${id}/import`, { label: opts.label, auto_analyze: opts.autoAnalyze })
  } catch (e) {
    failure = e as Error
  } finally {
    opts.signal.removeEventListener("abort", onCancel)
  }
  void api(`/api/uploads/${id}`, { method: "DELETE" }).catch(() => { /* best effort */ })
  if (opts.signal.aborted) throw new Error("Upload cancelled")
  throw new Error(`Upload stopped after ${done} of ${total} files: ${failure?.message ?? "unknown error"}`)
}
