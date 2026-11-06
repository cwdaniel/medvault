"use client"

// "Ask the AI": general conversations with the text model, no image needed.
// Resizable: conversation list | messages.

import * as React from "react"
import { useDefaultLayout } from "react-resizable-panels"
import { Loader2Icon, PlusIcon, SendIcon, XIcon } from "lucide-react"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { api, post, type ChatMessage, type Conversation } from "@/lib/api"
import { cn } from "@/lib/utils"
import { useMV } from "./store"
import { RichText } from "./rich-text"

const storage = typeof window !== "undefined" ? window.localStorage : undefined

export function ChatView() {
  const { status } = useMV()
  const layout = useDefaultLayout({ id: "mv-chat", storage })
  const [convs, setConvs] = React.useState<Conversation[]>([])
  const [conv, setConv] = React.useState<number | null>(null)
  const [msgs, setMsgs] = React.useState<ChatMessage[]>([])
  const [text, setText] = React.useState("")
  const [records, setRecords] = React.useState(true)
  const [busy, setBusy] = React.useState(false)
  const [err, setErr] = React.useState<string | null>(null)
  const box = React.useRef<HTMLDivElement>(null)

  const loadConvs = React.useCallback(async () => { setConvs(await api<Conversation[]>("/api/chats")) }, [])
  React.useEffect(() => { api<Conversation[]>("/api/chats").then(setConvs).catch(() => {}) }, [])
  const selectConv = (id: number | null) => {
    setConv(id); setErr(null); setMsgs([])
    if (id != null) api<ChatMessage[]>(`/api/chats/${id}`).then(setMsgs).catch(() => {})
  }
  React.useEffect(() => { box.current?.scrollTo({ top: box.current.scrollHeight }) }, [msgs, busy])

  const send = async () => {
    const t = text.trim()
    if (!t || busy) return
    setBusy(true); setErr(null); setText("")
    setMsgs((m) => [...m, { role: "user", content: t, created_at: Date.now() / 1000 }])
    try {
      const r = await post<{ conv_id: number; reply: string }>("/api/chat", { conv_id: conv, message: t, include_records: records })
      setMsgs((m) => [...m, { role: "assistant", content: r.reply, created_at: Date.now() / 1000 }])
      if (conv !== r.conv_id) setConv(r.conv_id)
      loadConvs()
    } catch (e) {
      setErr((e as Error).message)
      setMsgs((m) => m.slice(0, -1)) // nothing was saved; let them retry
      setText(t)
    }
    setBusy(false)
  }

  const remove = async (id: number) => {
    if (!confirm("Delete this conversation?")) return
    await api(`/api/chats/${id}`, { method: "DELETE" })
    if (conv === id) selectConv(null)
    loadConvs()
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ResizablePanelGroup orientation="horizontal" id="mv-chat" className="min-h-0 flex-1" {...layout}>
        <ResizablePanel id="convs" defaultSize="22%" minSize="12%" collapsible>
          <div className="flex h-full flex-col gap-1 overflow-auto p-3">
            <Button className="mb-2 w-full" variant="secondary" onClick={() => selectConv(null)}><PlusIcon /> New conversation</Button>
            {convs.map((c) => (
              <div key={c.conv_id} onClick={() => selectConv(c.conv_id)}
                className={cn("group flex cursor-pointer items-center gap-1 rounded-md px-2 py-1.5 text-sm hover:bg-muted/60", conv === c.conv_id && "bg-muted")}>
                <span className="flex-1 truncate" title={c.first}>{c.first || "Conversation"}</span>
                <Button size="icon-xs" variant="ghost" className="opacity-0 group-hover:opacity-100" title="Delete"
                  onClick={(e) => { e.stopPropagation(); remove(c.conv_id) }}><XIcon /></Button>
              </div>
            ))}
            {!convs.length && <p className="px-2 text-xs text-muted-foreground">No conversations yet.</p>}
          </div>
        </ResizablePanel>
        <ResizableHandle withHandle />
        <ResizablePanel id="msgs" minSize="40%">
          <div className="flex h-full min-h-0 flex-col">
            <div ref={box} className="flex min-h-0 flex-1 flex-col gap-3 overflow-auto px-6 py-5">
              {!msgs.length && !busy && (
                <div className="m-auto max-w-md text-center text-sm leading-relaxed text-muted-foreground">
                  Ask {status?.ollama?.text_model || "the medical AI"} about a finding, a symptom, a medication, what a word in your report
                  means, or what to ask at your next appointment. It can see your health info and every exam&apos;s details and AI summary.
                </div>
              )}
              {msgs.map((m, i) => (
                <div key={i} className={cn("max-w-[min(760px,85%)] rounded-xl border px-4 py-2.5 text-[13.5px] leading-relaxed whitespace-pre-wrap",
                  m.role === "user" ? "self-end border-info/30 bg-info/10" : "self-start bg-card")}><RichText text={m.content} /></div>
              ))}
              {busy && (
                <div className="flex items-center gap-2 self-start rounded-xl border bg-card px-4 py-2.5 text-sm text-muted-foreground italic">
                  <Loader2Icon className="size-4 animate-spin" /> Thinking… (a big model can take a minute)
                </div>
              )}
              {err && <Alert variant="destructive"><AlertDescription>{err}</AlertDescription></Alert>}
            </div>
            <div className="border-t bg-card p-3">
              <Textarea rows={3} value={text} onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send() } }}
                placeholder="e.g. What is a hiatal hernia and how does it relate to my trouble swallowing? (Enter to send, Shift+Enter for a new line)" />
              <div className="mt-2 flex items-center gap-2">
                <Checkbox id="rec" checked={records} onCheckedChange={(v) => setRecords(!!v)} />
                <Label htmlFor="rec" className="flex-1 text-xs font-normal">Include my health info and exam results</Label>
                <Button onClick={send} disabled={busy || !text.trim()} className="bg-info text-black hover:bg-info/85"><SendIcon /> Send</Button>
              </div>
            </div>
          </div>
        </ResizablePanel>
      </ResizablePanelGroup>
      <div className="border-t px-4 py-2 text-[11.5px] text-muted-foreground lg:px-6">
        AI answers can be wrong or out of date. Use them to understand things and prepare questions — your doctor is the reference. For anything urgent, call your doctor or emergency services.
      </div>
    </div>
  )
}
