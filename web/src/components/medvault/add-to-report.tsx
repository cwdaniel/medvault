"use client"

// "Add to report…": a button that opens a dialog to pick an existing report or name a new one,
// then hands the report id to `send` (which posts the item(s)). Used by Compare, the tag card, the
// measurement card (kind "measurement") and the Questions view.

import * as React from "react"
import { FilePlusIcon, LoaderIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { api, post } from "@/lib/api"
import type { Report } from "@/lib/compare-api"
import { cn } from "@/lib/utils"
import { useMV } from "./store"

export function AddToReportButton({ send, label = "Add to report", heading, description, disabled, compact, className }: {
  /** posts to report `id`; may return the toast text (default "Added to “<report>”") */
  send: (id: number) => Promise<string | void>
  label?: string
  heading: string
  description: string
  disabled?: boolean
  compact?: boolean
  className?: string
}) {
  const { openReport } = useMV()
  const [open, setOpen] = React.useState(false)
  const [reports, setReports] = React.useState<Report[] | null>(null)
  const [pick, setPick] = React.useState<number | "new">("new")
  const [title, setTitle] = React.useState("")
  const [saving, setSaving] = React.useState(false)
  const start = () => {
    setOpen(true); setReports(null)
    api<Report[]>("/api/reports").then((r) => { setReports(r); setPick(r.length ? r[0].id : "new") })
      .catch((e) => { setReports([]); toast.error((e as Error).message) })
    setTitle(`For my appointment — ${new Date().toISOString().slice(0, 10)}`)
  }
  const save = async () => {
    setSaving(true)
    try {
      const id = pick === "new" ? (await post<{ id: number }>("/api/reports", { title })).id : pick
      const msg = await send(id)
      const name = pick === "new" ? title : reports?.find((r) => r.id === pick)?.title
      setOpen(false)
      toast.success(msg || `Added to “${name}”`, { action: { label: "Open report", onClick: () => openReport(id) } })
    } catch (e) { toast.error((e as Error).message) } finally { setSaving(false) }
  }
  return (
    <>
      <Button className={cn(!compact && "w-full", className)} size={compact ? "xs" : "default"} variant="outline" disabled={disabled} onClick={start}>
        <FilePlusIcon /> {label}
      </Button>
      <Dialog open={open} onOpenChange={(o) => !o && setOpen(false)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{heading}</DialogTitle>
            <DialogDescription>{description}</DialogDescription>
          </DialogHeader>
          <div className="grid gap-1.5">
            {reports === null && <div className="flex items-center gap-1.5 text-muted-foreground"><LoaderIcon className="size-3.5 animate-spin" /> Loading reports…</div>}
            {reports?.map((r) => (
              <button key={r.id} onClick={() => setPick(r.id)} aria-pressed={pick === r.id}
                className={cn("rounded-lg border px-3 py-2 text-left hover:bg-muted", pick === r.id && "border-info bg-info/10")}>
                <div className="font-medium">{r.title}</div>
                {r.appointment && <div className="text-xs text-muted-foreground">Appointment {r.appointment}</div>}
              </button>
            ))}
            {reports !== null && (
              <div role="button" tabIndex={-1} aria-pressed={pick === "new"}
                className={cn("grid gap-1.5 rounded-lg border px-3 py-2", pick === "new" && "border-info bg-info/10")}
                onClick={() => setPick("new")}>
                <Label htmlFor="mv-new-report" className="font-medium">New report</Label>
                <Input id="mv-new-report" value={title} onChange={(e) => setTitle(e.target.value)} onFocus={() => setPick("new")} />
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button onClick={save} disabled={saving || reports === null || (pick === "new" && !title.trim())}>
              {saving && <LoaderIcon className="animate-spin" />} Add
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
