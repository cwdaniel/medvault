"use client"

import * as React from "react"
import { toast } from "sonner"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import { Checkbox } from "@/components/ui/checkbox"
import { api, enc, post, type Profile } from "@/lib/api"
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
          <DialogTitle>My health info</DialogTitle>
          <DialogDescription>
            Given to the AI as background when it reads your images, writes summaries and answers questions. Leave anything blank.
            Stays on this PC, in <b>{p?.data_dir}</b>.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <Field label="Date of birth" hint={fromDisc("dob")}><Input type="date" value={v.dob} onChange={set("dob")} /></Field>
          <Field label="Sex" hint={fromDisc("sex")}><Input value={v.sex} onChange={set("sex")} placeholder="e.g. male" /></Field>
          <Field label="Conditions / history"><Textarea rows={3} value={v.conditions} onChange={set("conditions")} placeholder="e.g. acid reflux since 2022, asthma" /></Field>
          <Field label="Medications"><Textarea rows={2} value={v.medications} onChange={set("medications")} placeholder="e.g. omeprazole 20 mg daily" /></Field>
          <Field label="Allergies"><Input value={v.allergies} onChange={set("allergies")} placeholder="e.g. penicillin, iodine contrast" /></Field>
          <Field label="Surgeries / procedures"><Textarea rows={2} value={v.surgeries} onChange={set("surgeries")} placeholder="e.g. appendix removed 2015" /></Field>
          <Field label="Family history"><Textarea rows={2} value={v.family} onChange={set("family")} placeholder="e.g. father: esophageal cancer at 60" /></Field>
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
            <Textarea rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Trouble swallowing solids for 3 months, food feels stuck mid-chest" />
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
  const open = dialog === "import"
  const [auto, setAuto] = React.useState(true)
  const [cur, setCur] = React.useState("")          // folder being shown ("" = drives)
  const [typed, setTyped] = React.useState("")      // the path box (follows cur, user can edit)
  const [listing, setListing] = React.useState<FolderListing | null>(null)
  const [busy, setBusy] = React.useState(false)
  const [importing, setImporting] = React.useState(false)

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
    if (!open) return
    let start = ""
    try { start = localStorage.getItem(LAST_FOLDER_KEY) || "" } catch { /* private window etc. */ }
    const t = setTimeout(() => { void show(start) }, 0)   // after this render, not during the effect
    return () => clearTimeout(t)
  }, [open, show])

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

  const here = listing && !listing.error && cur
    ? listing.dicomdir || listing.dicom_files
      ? `${listing.dicomdir ? "DICOMDIR found" : ""}${listing.dicomdir && listing.dicom_files > 1 ? " · " : ""}${listing.dicom_files > 1 || !listing.dicomdir ? `${listing.dicom_files >= 500 ? "500+" : listing.dicom_files} image files here` : ""}`
      : listing.folders.some((f) => f.dicom) ? "No images in this folder itself; sub-folders hold them (importing here includes them)"
        : "No image files here yet — open a sub-folder, or import anyway to search inside"
    : null

  return (
    <Dialog open={open} onOpenChange={(o) => !o && setDialog(null)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Import a folder of scans</DialogTitle>
          <DialogDescription>Pick the folder that holds the images (a copied CD, a USB stick, a download). Everything inside it is imported, sub-folders included.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-2">
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" disabled={busy || !cur} title="Up one folder"
              onClick={() => show(listing?.parent ?? "")}>Up</Button>
            <Input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="C:\Scans\MR_Brain  (or browse below)"
              className="font-mono text-[12.5px]"
              onKeyDown={(e) => { if (e.key === "Enter") show(typed.trim()) }} onBlur={() => { if (typed.trim() !== cur) show(typed.trim()) }} />
          </div>
          <div className="max-h-64 min-h-24 overflow-y-auto rounded-md border bg-background text-sm">
            {listing?.error && <p className="p-3 text-destructive">{listing.error}</p>}
            {listing && !listing.error && listing.folders.length === 0 && <p className="p-3 text-muted-foreground">No sub-folders.</p>}
            {listing && !listing.error && listing.folders.map((f) => (
              <button key={f.path} type="button" onDoubleClick={() => show(f.path)} onClick={() => show(f.path)}
                className="flex w-full items-center gap-2 px-3 py-1.5 text-left hover:bg-accent">
                <span className="truncate">{f.name}</span>
                {f.dicom && <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">images</span>}
              </button>
            ))}
            {!listing && <p className="p-3 text-muted-foreground">Loading…</p>}
          </div>
          {here && <p className="text-[12.5px] text-muted-foreground">{here}</p>}
          <div className="flex items-center gap-2">
            <Checkbox id="auto" checked={auto} onCheckedChange={(v) => setAuto(!!v)} />
            <Label htmlFor="auto" className="text-[13px] font-normal">Run AI automatically after import</Label>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setDialog(null)}>Cancel</Button>
          <Button disabled={!cur || importing || !!listing?.error} onClick={go}>
            {importing ? "Starting…" : "Import this folder"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
