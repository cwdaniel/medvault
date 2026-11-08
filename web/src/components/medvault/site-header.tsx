"use client"

import { PresentationIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { SidebarTrigger } from "@/components/ui/sidebar"
import { Badge } from "@/components/ui/badge"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"
import { useMV } from "./store"

function Chip({ tone, label, tip }: { tone: "ok" | "warn" | "bad" | "plain"; label: string; tip?: string }) {
  const b = (
    <Badge
      variant="outline"
      className={cn(
        "font-normal",
        tone === "ok" && "border-ok/40 text-ok",
        tone === "warn" && "border-flag/40 text-flag",
        tone === "bad" && "border-destructive/40 text-destructive",
      )}
    >
      {label}
    </Badge>
  )
  if (!tip) return b
  return (
    <Tooltip>
      <TooltipTrigger render={<span />}>{b}</TooltipTrigger>
      <TooltipContent className="max-w-xs">{tip}</TooltipContent>
    </Tooltip>
  )
}

export function SiteHeader() {
  const { view, study, status, apptReturn, openAppointment } = useMV()
  const title = view.kind === "chat" ? "Ask the AI" : view.kind === "study" ? study?.description || "Untitled study"
    : view.kind === "compare" ? "Compare over time" : view.kind === "report" ? "Reports" : view.kind === "questions" ? "Questions" : view.kind === "fly" ? "Fly through 3D" : "MedVault"
  const o = status?.ollama
  return (
    <header className="no-print flex h-(--header-height) shrink-0 items-center gap-2 border-b">
      <div className="flex w-full items-center gap-1 px-4 lg:gap-2 lg:px-6">
        <SidebarTrigger className="-ml-1" />
        <Separator orientation="vertical" className="mx-2 h-4 data-vertical:self-auto" />
        <h1 className="truncate text-base font-medium">{title}</h1>
        {apptReturn != null && view.kind === "study" && (
          <Button size="sm" variant="secondary" className="ml-2 shrink-0" onClick={() => openAppointment(apptReturn)}
            title="Back to the appointment walkthrough, where you left it">
            <PresentationIcon /> Back to the walkthrough
          </Button>
        )}
        <div className="ml-auto hidden flex-wrap items-center gap-2 md:flex">
          {status && (
            <>
              {o?.ok
                ? o.vision_ok
                  ? <Chip tone="ok" label={`Vision: ${o.vision_model}`} tip={o.message || undefined} />
                  : <Chip tone="warn" label="Vision model: check" tip={o.message} />
                : <Chip tone="bad" label="Ollama offline" tip={o?.message} />}
              {o?.ok && (o.tools_ok
                ? <Chip tone="ok" label={`Assistant: ${o.tool_model}`} tip="The tool-calling model behind the Assistant" />
                : <Chip tone="warn" label="Assistant: no model" tip={`The Assistant needs a model with tool calling: ollama pull ${o.tool_model_wanted || "qwen3.6:35b"}`} />)}
              {status.totalseg
                ? <Chip tone="ok" label="TotalSegmentator" tip="Organ mapping for CT scans" />
                : <Chip tone="warn" label="TotalSegmentator: not installed" tip="See README step 4" />}
              <Chip tone={status.watcher === "watching" ? "ok" : "plain"}
                label={status.watcher === "watching" ? "Watching CD drives" : `Drive watcher: ${status.watcher}`} />
            </>
          )}
        </div>
      </div>
    </header>
  )
}
