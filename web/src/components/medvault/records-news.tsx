"use client"

// "Noticed an increase in LDL": what MedVault found in results that came in (medvault/records/watch.py). A notice wherever
// somebody is in the app, a number in the menu, and the list on top of Health records until it is dismissed.

import * as React from "react"
import { ActivityIcon, ArrowDownIcon, ArrowRightIcon, ArrowUpIcon, SparklesIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { api, post } from "@/lib/api"
import type { RecordKind, RecordNotice } from "@/lib/records-api"
import { failed, SideBySide, Unchecked, type Open } from "./records-parts"
import { useMV } from "./store"
import { Questions } from "./visit-questions"

type News = RecordNotice & { id: number; kind: RecordKind; date: string; place: string; read_by_ai: boolean }
const URL = "/api/records/news", EVENT = "records-news"
const TOLD = "mv-records-told"       // the notices already shown in this browser
const told = (): number[] => { try { return JSON.parse(localStorage.getItem(TOLD) || "[]") } catch { return [] } }

/** how many there are; shows the new ones */
export function useRecordNews() {
  const { openRecords } = useMV()
  const [n, setN] = React.useState(0)
  const open = React.useRef(openRecords)
  React.useEffect(() => { open.current = openRecords })
  React.useEffect(() => {
    let here = true
    const id = "records-news"
    const take = (news: News[]) => {
      if (!here) return
      setN(news.length)
      if (!news.length) toast.dismiss(id)
      const fresh = news.filter((x) => !told().includes(x.id))
      if (!fresh.length) return
      localStorage.setItem(TOLD, JSON.stringify([...told(), ...fresh.map((x) => x.id)].slice(-1000)))
      const one = fresh.length === 1 && fresh[0]
      toast.info(one ? one.title : `Noticed ${fresh.length} changes in new results`, {
        id, duration: Infinity, closeButton: true, description: one ? one.text : fresh.slice(0, 4).map((x) => x.title).join(". ") + (fresh.length > 4 ? ", and more." : "."),
        action: { label: "Show", onClick: () => open.current() },
      })
    }
    // asked by the page itself, which doesn't count as somebody using MedVault
    const look = () => api<News[]>(URL, { headers: { "X-Background": "1" } }).then((news) => { if (here) window.dispatchEvent(new CustomEvent(EVENT, { detail: news })) }).catch(() => {})
    const heard = (e: Event) => take((e as CustomEvent<News[]>).detail)
    window.addEventListener(EVENT, heard)
    void look()
    const t = setInterval(look, 60_000)
    return () => { here = false; clearInterval(t); window.removeEventListener(EVENT, heard); toast.dismiss(id) }
  }, [])
  return n
}

export function Noticed({ open, ask }: { open: (o: Open) => void; ask: (text: string) => void }) {
  const [news, setNews] = React.useState<News[]>([])
  const [all, setAll] = React.useState(false)
  const [asking, setAsking] = React.useState(false)
  React.useEffect(() => {
    const heard = (e: Event) => setNews((e as CustomEvent<News[]>).detail)
    window.addEventListener(EVENT, heard)
    api<News[]>(URL).then(setNews).catch(failed)
    return () => window.removeEventListener(EVENT, heard)
  }, [])
  const dismiss = (some: News[]) => post(`${URL}/seen`, { record_ids: some.map((x) => x.id) })
    .then(() => window.dispatchEvent(new CustomEvent(EVENT, { detail: news.filter((x) => !some.includes(x)) }))).catch(failed)
  if (!news.length) return null
  const shown = all ? news : news.slice(0, 4)
  return (
    <section className="grid gap-3 rounded-lg border border-info/40 bg-info/5 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="flex min-w-40 flex-1 items-center gap-2 font-semibold"><ActivityIcon className="size-4 text-info" /> Noticed in new results</h3>
        <Button size="sm" variant={asking ? "secondary" : "outline"} aria-expanded={asking} onClick={() => setAsking(!asking)}>What to ask</Button>
        <Button size="sm" variant="ghost" onClick={() => dismiss(news)}>Dismiss all</Button>
      </div>
      {asking && <Questions key={news.map((x) => x.id).join()} url="/api/records/questions" body={{ record_ids: news.slice(0, 40).map((x) => x.id) }} about="Changes in my new results"
        see={(id) => { const x = news.find((y) => y.id === id); return x ? { label: "See it", open: () => open({ id }) } : null }} />}
      <ul className="grid gap-2">
        {shown.map((x) => {
          const Icon = x.dir === "up" ? ArrowUpIcon : x.dir === "down" ? ArrowDownIcon : ArrowRightIcon
          return (
            <li key={x.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 rounded-lg border bg-card p-3 text-sm">
              <Icon className="mt-0.5 size-4 shrink-0 text-info" />
              <div className="grid min-w-48 flex-1 gap-0.5">
                <span className="flex flex-wrap items-center gap-2 font-medium break-words">{x.title}{x.by_ai && <Badge variant="secondary">Compared by AI</Badge>}{x.read_by_ai && <Unchecked />}</span>
                {x.rows?.length ? <SideBySide notice={x} date={x.date} /> : <span className="break-words text-muted-foreground">{x.text}{x.place && ` ${x.place}.`}</span>}
              </div>
              <span className="flex flex-wrap gap-1">
                <Button size="sm" variant="outline" onClick={() => open({ id: x.id })}>{x.old ? "New report" : "See it"}</Button>
                {x.old && <Button size="sm" variant="outline" onClick={() => open({ id: x.old!.id })}>Earlier report</Button>}
                <Button size="sm" variant="outline" onClick={() => ask(`MedVault noticed this in my new results: "${x.title}. ${x.text}" What does that mean in plain language, what else in my records could it have to do with, and what should I ask my doctor? (record ${x.id})`)}><SparklesIcon /> Ask the AI</Button>
                <Button size="icon-sm" variant="ghost" aria-label={`Dismiss: ${x.title}`} title="Dismiss" onClick={() => dismiss([x])}><XIcon /></Button>
              </span>
            </li>
          )
        })}
      </ul>
      {news.length > 4 && <Button size="sm" variant="ghost" className="justify-self-start" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${news.length}`}</Button>}
      <p className="text-xs text-muted-foreground">A change isn&apos;t always a problem, and MedVault can miss one. If something worries you or you feel unwell, call your doctor.</p>
    </section>
  )
}
