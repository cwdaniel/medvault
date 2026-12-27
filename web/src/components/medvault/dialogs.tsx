"use client"

import * as React from "react"
import { toast } from "sonner"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { Checkbox } from "@/components/ui/checkbox"
import { api, enc, post, type Job, type Profile } from "@/lib/api"
import { filterFiles, uploadFolder, type UploadRules } from "@/lib/upload"
import { usePeople } from "./people"
import { useMV } from "./store"

function Field({ label, hint, children }: { label: string; hint?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="grid gap-1.5 sm:grid-cols-[160px_1fr] sm:items-start sm:gap-3">
      <Label className="pt-2 text-[13px] font-normal text-muted-foreground">{label}</Label>
      <div className="grid gap-1">{children}{hint && <div className="text-xs text-muted-foreground">{hint}</div>}</div>
    </div>
  )
}

const KEYS = ["dob", "sex", "conditions", "medications", "allergies", "surgeries", "family", "other"] as const
type Key = (typeof KEYS)[number]

export function ProfileDialog() {
  const { dialog, setDialog, study, openStudy } = useMV()
  const { person } = usePeople()
  const open = dialog === "profile"
  const [p, setP] = React.useState<Profile | null>(null)
  const [v, setV] = React.useState<Record<Key, string>>(Object.fromEntries(KEYS.map((k) => [k, ""])) as Record<Key, string>)
  React.useEffect(() => {
    if (!open) return
    api<Profile>("/api/profile").then((r) => { setP(r); setV(Object.fromEntries(KEYS.map((k) => [k, r[k] || ""])) as Record<Key, string>) })
      .catch((e) => toast.error(e.message))
  }, [open])
  const set = (k: Key) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setV((o) => ({ ...o, [k]: e.target.value }))
  const fromDisc = (k: "dob" | "sex") => !v[k] && p?.from_disc[k]
    ? <>Your disc says {p.from_disc[k]} — <button className="text-info underline" onClick={() => setV((o) => ({ ...o, [k]: p.from_disc[k] }))}>use it</button></> : null
  const save = async () => {
    try { await post("/api/profile", v, "PUT"); setDialog(null); toast.success("Saved"); if (study) openStudy(study.study_uid, true) }
    catch (e) { toast.error((e as Error).message) }
  }
  return (
    <Dialog open={open} onOpenChange={(o) => !o && setDialog(null)}>
      <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Health info: {person.name}</DialogTitle>
          <DialogDescription>
            Given to the AI as background when it reads your images, writes summaries and answers questions. Leave anything blank.
            Stays on this PC, in <b>{p?.data_dir}</b>.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <Field label="Date of birth" hint={fromDisc("dob")}><Input type="date" value={v.dob} onChange={set("dob")} /></Field>
          <Field label="Sex" hint={fromDisc("sex")}><Input value={v.sex} onChange={set("sex")} placeholder="e.g. male" /></Field>
          <Field label="Conditions / history"><Textarea rows={3} value={v.conditions} onChange={set("conditions")} placeholder="e.g. high blood pressure, asthma" /></Field>
          <Field label="Medications"><Textarea rows={2} value={v.medications} onChange={set("medications")} placeholder="e.g. lisinopril 10 mg daily" /></Field>
          <Field label="Allergies"><Input value={v.allergies} onChange={set("allergies")} placeholder="e.g. penicillin, iodine contrast" /></Field>
          <Field label="Surgeries / procedures"><Textarea rows={2} value={v.surgeries} onChange={set("surgeries")} placeholder="e.g. knee arthroscopy 2018" /></Field>
          <Field label="Family history"><Textarea rows={2} value={v.family} onChange={set("family")} placeholder="e.g. mother: type 2 diabetes" /></Field>
          <Field label="Anything else"><Textarea rows={2} value={v.other} onChange={set("other")} placeholder="Smoking, alcohol, job, sports injuries…" /></Field>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setDialog(null)}>Cancel</Button>
          <Button onClick={save}>Save</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function DetailsDialog() {
  const { dialog, setDialog, study } = useMV()
  if (!study) return null
  const open = dialog === "details"
  return (
    <Dialog open={open} onOpenChange={(o) => !o && setDialog(null)}>
      {/* keyed so the form starts from the saved values each time it opens */}
      {open && <DetailsForm key={study.study_uid} study={study} />}
    </Dialog>
  )
}

function DetailsForm({ study }: { study: NonNullable<ReturnType<typeof useMV>["study"]> }) {
  const { setDialog, openStudy } = useMV()
  const [reason, setReason] = React.useState(study.reason || "")
  const [notes, setNotes] = React.useState(study.clinical_notes || "")
  const save = async () => {
    try {
      await post(`/api/studies/${enc(study.study_uid)}/details`, { reason, clinical_notes: notes }, "PUT")
      setDialog(null); toast.success("Saved — re-run the AI to use it"); openStudy(study.study_uid, true)
    } catch (e) { toast.error((e as Error).message) }
  }
  return (
    <>
      <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Visit details — {study.description || "this exam"}</DialogTitle>
          <DialogDescription>The AI uses this for this exam&apos;s summary and questions. Re-run the AI after changing it.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <Field label="Reason for the exam / symptoms">
            <Textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Headaches for 2 months, worse in the morning" />
          </Field>
          <Field label="Doctor's / radiologist's notes">
            <Textarea rows={8} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Paste the radiology report or anything the doctor told you about this exam" />
          </Field>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setDialog(null)}>Cancel</Button>
          <Button onClick={save}>Save</Button>
        </DialogFooter>
      </DialogContent>
    </>
  )
}

type FolderListing = {
  path: string; parent: string | null
  folders: { name: string; path: string; dicom: boolean }[]
  dicom_files: number; dicomdir: boolean; error: string | null
}

const LAST_FOLDER_KEY = "mv-import-folder"

/** Point MedVault at a folder on this PC (a copied CD, a USB stick, a download): browse drives
 *  and sub-folders, or type a path; folders that look like they hold DICOM files are marked. */
export function ImportDialog() {
  const { dialog, setDialog } = useMV()
  const { me, person } = usePeople()
  const open = dialog === "import"
  const browse = me.server_owner   // folders on the server: only for whoever runs it
  const [auto, setAuto] = React.useState(true)
  const [cur, setCur] = React.useState("")          // folder being shown ("" = drives)
  const [typed, setTyped] = React.useState("")      // the path box (follows cur, user can edit)
  const [listing, setListing] = React.useState<FolderListing | null>(null)
  const [busy, setBusy] = React.useState(false)
  const [importing, setImporting] = React.useState(false)
  // "Choose folder…": the picked folder's scan files, uploaded then imported
  const [rules, setRules] = React.useState<UploadRules | null>(null)
  const [picked, setPicked] = React.useState<{ name: string; files: File[] } | null>(null)
  const [sent, setSent] = React.useState<{ done: number; total: number } | null>(null)
  // the browser lists every file of the picked folder before handing them over: a CD takes a
  // minute or two, and meanwhile the browser opens no other folder window
  const [reading, setReading] = React.useState(false)
  const pickRef = React.useRef<HTMLInputElement>(null)
  const abortRef = React.useRef<AbortController | null>(null)
  const uploading = sent !== null

  const show = React.useCallback(async (p: string) => {
    setBusy(true)
    try {
      const l = await api<FolderListing>(`/api/folders?path=${enc(p)}`)
      setListing(l)
      if (!l.error) { setCur(l.path); setTyped(l.path) }
    } catch (e) { toast.error((e as Error).message) }
    finally { setBusy(false) }
  }, [])

  // on open: start where the last import came from (per browser), else the drives
  React.useEffect(() => {
    if (!open || !browse) return
    let start = ""
    try { start = localStorage.getItem(LAST_FOLDER_KEY) || "" } catch { /* private window etc. */ }
    const t = setTimeout(() => { void show(start) }, 0)   // after this render, not during the effect
    return () => clearTimeout(t)
  }, [open, browse, show])

  // a remembered folder that this server can't see (e.g. a Windows path, now running in Docker):
  // fall back to the top level instead of showing an error
  React.useEffect(() => {
    if (!open || !listing?.error || cur) return
    const t = setTimeout(() => { void show("") }, 0)
    return () => clearTimeout(t)
  }, [open, listing, cur, show])

  // on open: which files to upload (the importer's rules); on close: forget the pick, stop uploads
  React.useEffect(() => {
    if (!open) {
      abortRef.current?.abort()
      const t = setTimeout(() => { setPicked(null); setSent(null) }, 0)
      return () => clearTimeout(t)
    }
    api<UploadRules>("/api/uploads/rules").then(setRules).catch((e) => toast.error((e as Error).message))
  }, [open])

  // webkitdirectory isn't in React's input props: set it on the element. "cancel" (folder window
  // closed without a pick) isn't a React input event either.
  React.useEffect(() => {
    const el = pickRef.current
    if (!el) return
    el.setAttribute("webkitdirectory", "")
    const done = () => setReading(false)
    el.addEventListener("cancel", done)
    return () => el.removeEventListener("cancel", done)
  })
  React.useEffect(() => {
    if (open) return
    const t = setTimeout(() => setReading(false), 0)
    return () => clearTimeout(t)
  }, [open])

  const onPick = (list: FileList | null) => {
    setReading(false)
    const all = Array.from(list ?? [])
    if (!all.length || !rules) return
    const name = (all[0].webkitRelativePath || all[0].name).split("/")[0]
    setPicked({ name, files: filterFiles(all, rules) })
  }

  const upload = async () => {
    if (!picked?.files.length) return
    const ctl = new AbortController()
    abortRef.current = ctl
    setSent({ done: 0, total: picked.files.length })
    try {
      await uploadFolder(picked.files, {
        label: picked.name, autoAnalyze: auto, signal: ctl.signal,
        onProgress: (done, total) => setSent({ done, total }),
      })
      setDialog(null); toast.success("Upload finished — importing now, see Activity")
    } catch (e) {
      if (!ctl.signal.aborted) toast.error((e as Error).message)
      setSent(null)
    } finally { abortRef.current = null }
  }

  const pickedMB = picked ? picked.files.reduce((n, f) => n + f.size, 0) / 1e6 : 0

  const go = async () => {
    const p = cur.trim()
    if (!p) return
    setImporting(true)
    try {
      await post("/api/import", { path: p, label: p, auto_analyze: auto })
      try { localStorage.setItem(LAST_FOLDER_KEY, p) } catch { /* ignore */ }
      setDialog(null); toast.success("Import started — see Activity")
    } catch (e) { toast.error((e as Error).message) }
    finally { setImporting(false) }
  }

  const isEmpty = !!listing && !listing.error && !listing.dicomdir && !listing.dicom_files && listing.folders.length === 0
  const here = listing && !listing.error && cur
    ? listing.dicomdir || listing.dicom_files
      ? `${listing.dicomdir ? "DICOMDIR found" : ""}${listing.dicomdir && listing.dicom_files > 1 ? " · " : ""}${listing.dicom_files > 1 || !listing.dicomdir ? `${listing.dicom_files >= 500 ? "500+" : listing.dicom_files} image files here` : ""}`
      : listing.folders.some((f) => f.dicom) ? "No images in this folder itself; sub-folders hold them (importing here includes them)"
        : listing.folders.length === 0 ? "This folder is empty: nothing to import"
          : "No image files here yet — open a sub-folder, or import anyway to search inside"
    : null

  return (
    <Dialog open={open} onOpenChange={(o) => !o && setDialog(null)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Import a folder of scans</DialogTitle>
          <DialogDescription>Pick the folder that holds the images (a copied CD, a USB stick, a download). Everything inside it is imported, sub-folders included. The scans go to <b>{person.name}</b>.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-2">
          <Label className="text-[13px]">Upload a folder from this computer</Label>
          <div className="flex items-center gap-2">
            <input ref={pickRef} type="file" multiple hidden onChange={(e) => { onPick(e.target.files); e.target.value = "" }} />
            <Button variant="outline" size="sm" disabled={!rules || uploading || reading}
              onClick={() => { setReading(true); setPicked(null); pickRef.current?.click() }}>Choose folder…</Button>
            {reading && (
              <span className="text-[12.5px] text-muted-foreground">
                Reading the folder… a CD can take a minute or two
              </span>
            )}
            {picked && !reading && (
              <span className="truncate text-[12.5px] text-muted-foreground">
                {picked.files.length
                  ? `${picked.name} · ${picked.files.length.toLocaleString()} scan files · ${pickedMB < 10 ? pickedMB.toFixed(1) : Math.round(pickedMB).toLocaleString()} MB`
                  : `${picked.name} · No scan files found in that folder`}
              </span>
            )}
          </div>
          {sent && (
            <div className="grid gap-1">
              <div className="h-2 overflow-hidden rounded bg-muted">
                <div className="h-full bg-primary transition-[width]" style={{ width: `${sent.total ? (100 * sent.done) / sent.total : 0}%` }} />
              </div>
              <p className="text-[12.5px] text-muted-foreground">{sent.done.toLocaleString()} / {sent.total.toLocaleString()} files</p>
            </div>
          )}
          {browse && <>
          <div className="my-1 flex items-center gap-2 text-[12px] text-muted-foreground">
            <div className="h-px flex-1 bg-border" />or browse folders MedVault can see<div className="h-px flex-1 bg-border" />
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" disabled={busy || !cur || uploading} title="Up one folder"
              onClick={() => show(listing?.parent ?? "")}>Up</Button>
            <Input value={typed} disabled={uploading} onChange={(e) => setTyped(e.target.value)} placeholder="C:\Scans\MR_Brain  (or browse below)"
              className="font-mono text-[12.5px]"
              onKeyDown={(e) => { if (e.key === "Enter") show(typed.trim()) }} onBlur={() => { if (typed.trim() !== cur) show(typed.trim()) }} />
          </div>
          <div className="max-h-64 min-h-24 overflow-y-auto rounded-md border bg-background text-sm">
            {listing?.error && <p className="p-3 text-destructive">{listing.error}</p>}
            {listing && !listing.error && listing.folders.length === 0 && <p className="p-3 text-muted-foreground">No sub-folders.</p>}
            {listing && !listing.error && listing.folders.map((f) => (
              <button key={f.path} type="button" disabled={uploading} onDoubleClick={() => show(f.path)} onClick={() => { setPicked(null); void show(f.path) }}
                className="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-accent">
                <span className="truncate">{f.name}</span>
                {f.dicom && <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">images</span>}
              </button>
            ))}
            {!listing && <p className="p-3 text-muted-foreground">Loading…</p>}
          </div>
          {here && <p className="text-[12.5px] text-muted-foreground">{here}</p>}
          </>}
          <div className="flex items-center gap-2">
            <Checkbox id="auto" checked={auto} disabled={uploading} onCheckedChange={(v) => setAuto(!!v)} />
            <Label htmlFor="auto" className="text-[13px] font-normal">Run AI automatically after import</Label>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setDialog(null)}>Cancel</Button>
          {picked
            ? <Button disabled={!picked.files.length || uploading} onClick={upload}>
                {uploading ? "Uploading…" : "Upload and import"}
              </Button>
            : <Button disabled={!cur || importing || reading || !!listing?.error || isEmpty} onClick={go}>
                {importing ? "Starting…" : "Import this folder"}
              </Button>}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** An import found scans that may not be the open person's: whose are they? */
export function WhoseScansDialog() {
  const { dialog, setDialog, jobs } = useMV()
  const job = jobs.find((j) => j.status === "asking" && j.question)
  return (
    <Dialog open={dialog === "whose" && !!job} onOpenChange={(o) => !o && setDialog(null)}>
      {job && <WhoseScans key={job.id} id={job.id} asked={job.question!} />}
    </Dialog>
  )
}

const LEAVE_OUT = "leave", NEW = "new"
const isoDate = (d?: string) => (d?.length === 8 ? `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6)}` : "")

function WhoseScans({ id, asked }: { id: number; asked: NonNullable<Job["question"]> }) {
  const { setDialog } = useMV()
  const { me, reload } = usePeople()
  const [busy, setBusy] = React.useState(false)
  // somebody born that day is a good first guess
  const [who, setWho] = React.useState<Record<string, string>>(() => Object.fromEntries(asked.map((a) => {
    const same = me.profiles.filter((p) => p.dob && p.dob === isoDate(a.birth))
    return [a.key, same.length === 1 ? String(same[0].id) : ""]
  })))
  const save = async () => {
    setBusy(true)
    try {
      const answers: Record<string, number | null> = {}
      for (const a of asked) {
        const w = who[a.key]
        answers[a.key] = w === LEAVE_OUT ? null
          : w === NEW ? (await post<{ id: number }>("/api/profiles", { name: a.name || "New person", dob: isoDate(a.birth) })).id : Number(w)
        if (w === NEW) { setWho((o) => ({ ...o, [a.key]: String(answers[a.key]) })); await reload() }   // not twice if a later step fails
      }
      await post(`/api/imports/${id}/answer`, { answers })
      setDialog(null); toast.success("Importing now, see Activity")
    } catch (e) { toast.error((e as Error).message) }
    finally { setBusy(false) }
  }
  return (
    <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>Whose scans are these?</DialogTitle>
        <DialogDescription>The name or date of birth on the disc doesn&apos;t match. Nothing is imported until you choose.</DialogDescription>
      </DialogHeader>
      <div className="grid gap-4">
        {asked.map((a) => (
          <div key={a.key} className="grid gap-1.5">
            <Label htmlFor={`whose-${a.key}`} className="flex-wrap">
              {a.name || "No name on the disc"}
              <span className="font-normal text-muted-foreground">{a.birth ? `born ${isoDate(a.birth) || a.birth}, ` : ""}{a.images.toLocaleString()} {a.images === 1 ? "image" : "images"}</span>
            </Label>
            <select id={`whose-${a.key}`} value={who[a.key]} disabled={busy} onChange={(e) => setWho((o) => ({ ...o, [a.key]: e.target.value }))}
              className="h-9 w-full rounded-md border border-input bg-background px-2 text-sm">
              <option value="" disabled>Choose…</option>
              {me.profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              <option value={NEW}>Add {a.name || "a new person"} to MedVault</option>
              <option value={LEAVE_OUT}>Leave these scans out</option>
            </select>
          </div>
        ))}
      </div>
      <DialogFooter>
        <Button variant="outline" onClick={() => setDialog(null)}>Later</Button>
        <Button disabled={busy || asked.some((a) => !who[a.key])} onClick={save}>{busy ? "Saving…" : "Import"}</Button>
      </DialogFooter>
    </DialogContent>
  )
}
