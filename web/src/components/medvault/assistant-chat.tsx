"use client"

// The Assistant's chat: messages, the steps each reply took (collapsed under it), the live step
// while the model works, and the box to type in. `compact` is the side-panel form (a small
// conversation picker instead of the list); the full form is the "Ask the AI" page. The
// conversation itself lives in the store (it follows the user from the page into the viewer).

import * as React from "react"
import { CheckIcon, ChevronRightIcon, Loader2Icon, PlusIcon, ScanLineIcon, SendIcon, XIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { api, type ChatMessage, type Conversation } from "@/lib/api"
import type { AssistantStep, FindingCard, ViewerOp } from "@/lib/assistant-api"
import { cn } from "@/lib/utils"
import { useMV } from "./store"
import { RichText } from "./rich-text"

function Steps({ steps }: { steps: AssistantStep[] }) {
  const [open, setOpen] = React.useState(false)
  if (!steps.length) return null
  return (
    <div className="mt-1.5 border-t pt-1.5 text-[12px] text-muted-foreground">
      <button type="button" className="flex items-center gap-1 hover:text-foreground" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <ChevronRightIcon className={cn("size-3.5 transition-transform", open && "rotate-90")} />
        {steps.length === 1 ? "1 step" : `${steps.length} steps`}
      </button>
      {open && (
        <ol className="mt-1 flex flex-col gap-1.5 pl-1">
          {steps.map((s, i) => (
            <li key={i} className="flex gap-1.5">
              {s.ok === false ? <XIcon className="mt-0.5 size-3.5 shrink-0 text-destructive" /> : <CheckIcon className="mt-0.5 size-3.5 shrink-0 text-ok" />}
              <div className="min-w-0">
                <div className="font-medium text-foreground/80">{s.title}</div>
                {s.text && <div className="whitespace-pre-wrap break-words">{s.text}</div>}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

/** what a reply left behind, so its result can be reopened later: the scan it opened (a click
 * replays the reply's view ops: open it there, focus the finding, 3D…) and the measurements it
 * found or measured (a picture each, the measurement drawn on its image; a click opens it) */
function Cards({ cards, ops, compact }: { cards: FindingCard[]; ops?: ViewerOp[]; compact: boolean }) {
  const { openMeasurement, openStudy, runOps } = useMV()
  const [gone, setGone] = React.useState<number[]>([])   // measurements deleted since (snapshot 404)
  if (!cards.length) return null
  const size = compact ? 320 : 480
  return (
    <div className={cn("mt-2 grid gap-2", compact ? "grid-cols-2" : "grid-cols-[repeat(auto-fill,minmax(180px,1fr))]")}>
      {cards.map((c) => c.kind === "scan" ? (
        <button key={`scan-${c.series_uid}`} type="button" title={`Open ${c.label} as it was shown here`}
          onClick={() => (ops?.length ? runOps(ops) : openStudy(c.study_uid, false, c.series_uid)).catch(() => {})}
          className="flex flex-col overflow-hidden rounded-lg border border-info/40 bg-background text-left transition-colors hover:border-info">
          {/* eslint-disable-next-line @next/next/no-img-element -- a dynamic same-origin PNG; next/image would add nothing */}
          <img src={c.image_index != null ? `/api/series/${encodeURIComponent(c.series_uid)}/image/${c.image_index}?size=${size}` : `/api/series/${encodeURIComponent(c.series_uid)}/thumb`}
            alt={`${c.label}, the image the assistant showed`} loading="lazy" className="aspect-square w-full bg-black object-contain" />
          <div className="flex items-center gap-1.5 px-2 py-1.5 text-[12px]">
            <ScanLineIcon className="size-3.5 shrink-0 text-info" />
            <span className="min-w-0 flex-1 truncate font-medium">{c.label}</span>
            <span className="shrink-0 text-muted-foreground">{c.text}</span>
          </div>
        </button>
      ) : (
        <button key={`m-${c.id}`} type="button" disabled={gone.includes(c.id)}
          title={gone.includes(c.id) ? `${c.label} was deleted since` : `Open ${c.label} in the viewer`}
          onClick={() => openMeasurement({ id: c.id, study_uid: c.study_uid, series_uid: c.series_uid }).catch(() => {})}
          className="flex flex-col overflow-hidden rounded-lg border bg-background text-left transition-colors hover:border-info/60 disabled:opacity-60">
          {gone.includes(c.id)
            ? <div className="flex aspect-square w-full items-center justify-center bg-muted text-[12px] text-muted-foreground">deleted since</div>
            // eslint-disable-next-line @next/next/no-img-element -- a dynamic same-origin PNG; next/image would add nothing
            : <img src={`/api/measurements/${c.id}/snapshot.png?size=${size}`} alt={`${c.label} on its image`} loading="lazy"
              onError={() => setGone((g) => g.includes(c.id) ? g : [...g, c.id])}
              className="aspect-square w-full bg-black object-contain" />}
          <div className="flex items-center gap-1.5 px-2 py-1.5 text-[12px]">
            <span className="size-2.5 shrink-0 rounded-full" style={{ background: c.color || "#999" }} />
            <span className="min-w-0 flex-1 truncate font-medium">{c.label}</span>
            <span className="shrink-0 text-muted-foreground">{c.text}</span>
          </div>
        </button>
      ))}
    </div>
  )
}

export function AssistantChat({ compact = false }: { compact?: boolean }) {
  const { status, assistant, assistantSend, assistantSelect } = useMV()
  const [convs, setConvs] = React.useState<Conversation[]>([])
  const [text, setText] = React.useState("")
  const box = React.useRef<HTMLDivElement>(null)
  const loadConvs = React.useCallback(() => { api<Conversation[]>("/api/chats").then(setConvs).catch(() => {}) }, [])
  React.useEffect(() => { loadConvs() }, [loadConvs, assistant.tick])
  React.useEffect(() => { box.current?.scrollTo({ top: box.current.scrollHeight }) }, [assistant.msgs, assistant.busy, assistant.live])

  const send = () => {
    const t = text.trim()
    if (!t || assistant.busy) return
    setText("")
    assistantSend(t).catch(() => setText(t))
  }
  const remove = async (id: number) => {
    if (!confirm("Delete this conversation?")) return
    await api(`/api/chats/${id}`, { method: "DELETE" })
    if (assistant.conv === id) assistantSelect(null)
    loadConvs()
  }
  const model = status?.ollama?.tool_model
  const noModel = status && status.ollama && !status.ollama.tools_ok

  const messages = (
    <div ref={box} className={cn("flex min-h-0 flex-1 flex-col gap-3 overflow-auto", compact ? "px-0.5 py-2" : "px-6 py-5")}>
      {!assistant.msgs.length && !assistant.busy && (
        <div className={cn("text-sm leading-relaxed text-muted-foreground", compact ? "px-1 text-[12.5px]" : "m-auto max-w-md text-center")}>
          {compact
            ? <>Ask about this scan: &ldquo;how big is my left hippocampus?&rdquo;, &ldquo;show only the ventricles in 3D&rdquo;, &ldquo;find abnormalities&rdquo;, or click a spot and ask &ldquo;how big is this?&rdquo;. Every number comes from a tool, and the steps show under each answer.</>
            : <>Ask {model || "the assistant"} to open a scan, map and measure structures, find abnormalities, compare dates, show things in 3D, or explain a finding. It works the viewer for you; every number in its answers comes from a measurement tool, and the steps show under each answer.</>}
        </div>
      )}
      {assistant.msgs.map((m, i) => (
        <div key={i} className={cn("rounded-xl border px-3.5 py-2 text-[13.5px] leading-relaxed whitespace-pre-wrap",
          compact ? "max-w-full" : "max-w-[min(760px,85%)]",
          m.role === "user" ? "self-end border-info/30 bg-info/10" : "self-start bg-card")}>
          <RichText text={m.content} />
          {m.role === "assistant" && m.meta?.cards && <Cards cards={m.meta.cards} ops={m.meta.ops} compact={compact} />}
          {m.role === "assistant" && m.meta?.steps && <Steps steps={m.meta.steps} />}
        </div>
      ))}
      {assistant.busy && (
        <div className="flex items-center gap-2 self-start rounded-xl border bg-card px-3.5 py-2 text-sm text-muted-foreground italic">
          <Loader2Icon className="size-4 animate-spin" /> {assistant.live || "Thinking…"}
        </div>
      )}
      {assistant.err && <Alert variant="destructive"><AlertDescription>{assistant.err}</AlertDescription></Alert>}
      {noModel && (
        <Alert><AlertDescription>The Assistant needs a model with tool calling. Run <code>ollama pull {status.ollama.tool_model_wanted}</code> and reload.</AlertDescription></Alert>
      )}
    </div>
  )

  const input = (
    <div className={cn("border-t bg-card", compact ? "pt-2" : "p-3")}>
      <Textarea rows={compact ? 2 : 3} value={text} onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send() } }}
        placeholder={compact ? "Ask about this scan… (Enter to send)" : "e.g. Open my newest brain scan and tell me the size of each ventricle (Enter to send, Shift+Enter for a new line)"} />
      <div className="mt-2 flex items-center gap-2">
        {compact && (
          <select className="h-7 min-w-0 flex-1 rounded-md border bg-background px-1.5 text-xs" value={assistant.conv ?? ""}
            onChange={(e) => assistantSelect(e.target.value ? Number(e.target.value) : null)} aria-label="Conversation">
            <option value="">New conversation</option>
            {convs.map((c) => <option key={c.conv_id} value={c.conv_id}>{(c.first || "Conversation").slice(0, 60)}</option>)}
          </select>
        )}
        {!compact && <span className="flex-1 text-xs text-muted-foreground">{model ? `Model: ${model}` : ""}</span>}
        <Button size={compact ? "sm" : "default"} onClick={send} disabled={assistant.busy || !text.trim()} className="bg-info text-black hover:bg-info/85"><SendIcon /> Send</Button>
      </div>
    </div>
  )

  if (compact) return <div className="flex h-full min-h-[320px] flex-col">{messages}{input}</div>

  return (
    <div className="flex h-full min-h-0">
      <div className="hidden w-60 shrink-0 flex-col gap-1 overflow-auto border-r p-3 md:flex">
        <Button className="mb-2 w-full" variant="secondary" onClick={() => assistantSelect(null)}><PlusIcon /> New conversation</Button>
        {convs.map((c) => (
          <div key={c.conv_id} onClick={() => assistantSelect(c.conv_id)}
            className={cn("group flex cursor-pointer items-center gap-1 rounded-md px-2 py-1.5 text-sm hover:bg-muted/60", assistant.conv === c.conv_id && "bg-muted")}>
            <span className="flex-1 truncate" title={c.first}>{c.first || "Conversation"}</span>
            <Button size="icon-xs" variant="ghost" className="opacity-0 group-hover:opacity-100" title="Delete"
              onClick={(e) => { e.stopPropagation(); remove(c.conv_id) }}><XIcon /></Button>
          </div>
        ))}
        {!convs.length && <p className="px-2 text-xs text-muted-foreground">No conversations yet.</p>}
      </div>
      <div className="flex min-h-0 flex-1 flex-col">{messages}{input}</div>
    </div>
  )
}

export type { ChatMessage }
