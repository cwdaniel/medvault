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

export function ImportDialog() {
  const { dialog, setDialog, status } = useMV()
  const open = dialog === "import"
  const [path, setPath] = React.useState("")
  const [auto, setAuto] = React.useState(true)
  const media = status?.media || []
  const go = async (p: string, label: string) => {
    try { await post("/api/import", { path: p, label, auto_analyze: auto }); setDialog(null); toast.success("Import started — see Activity") }
    catch (e) { toast.error((e as Error).message) }
  }
  return (
    <Dialog open={open} onOpenChange={(o) => !o && setDialog(null)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Import images</DialogTitle>
          <DialogDescription>Inserting a disc imports it automatically. You can also import a drive or a folder you&apos;ve copied.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          {media.length ? media.map((d) => (
            <div key={d.root} className="flex items-center gap-2 text-sm">
              <div className="flex-1">{d.type} <b>{d.root}</b> {d.label}</div>
              <Button size="sm" onClick={() => go(d.root, `${d.type} ${d.root} — ${d.label}`)}>Import</Button>
            </div>
          )) : <p className="text-sm text-muted-foreground">No CD or USB drive detected right now.</p>}
          <Label className="mt-1 text-[13px] font-normal text-muted-foreground">Or a folder on your PC (e.g. a copied CD):</Label>
          <Input value={path} onChange={(e) => setPath(e.target.value)} placeholder="C:\Scans\MR_Brain"
            onKeyDown={(e) => { if (e.key === "Enter" && path.trim()) go(path.trim(), path.trim()) }} />
          <div className="flex items-center gap-2">
            <Checkbox id="auto" checked={auto} onCheckedChange={(v) => setAuto(!!v)} />
            <Label htmlFor="auto" className="text-[13px] font-normal">Run AI automatically after import</Label>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setDialog(null)}>Cancel</Button>
          <Button disabled={!path.trim()} onClick={() => go(path.trim(), path.trim())}>Import folder</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
