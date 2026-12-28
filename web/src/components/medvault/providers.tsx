"use client"

// Who the doctors in the health records are: NPI, specialty, office and phone (medvault/records/providers.py). The hospital says
// so where it may; for the others there is a button that asks the US government's public list of providers.

import * as React from "react"
import { ExternalLinkIcon, Loader2Icon, MapPinIcon, PhoneIcon, PrinterIcon, SearchIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { api, post } from "@/lib/api"
import type { Provider } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { usePeople } from "./people"
import { Public } from "./provider-public"

const STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA PR RI SC SD TN TX UT "
  + "VT VA WA WV WI WY").split(" ")
const failed = (e: unknown) => { toast.error((e as Error).message) }

export function Providers() {
  const { person } = usePeople()
  const [all, setAll] = React.useState<Provider[] | null>(null)
  const [states, setStates] = React.useState<string[]>(() => {      // the ones of last time
    try { return JSON.parse(localStorage.getItem("mv-provider-states") || "[]") } catch { return [] }
  })
  const [words, setWords] = React.useState("")
  const [busy, setBusy] = React.useState(false)
  const load = React.useCallback(() => api<Provider[]>("/api/records/providers").then(setAll).catch(failed), [])
  React.useEffect(() => { void load() }, [load])

  const run = async (what: () => Promise<unknown>) => {
    setBusy(true)
    try { await what(); await load() } catch (e) { failed(e) } finally { setBusy(false) }
  }
  const choose = (some: string[]) => { setStates(some); try { localStorage.setItem("mv-provider-states", JSON.stringify(some)) } catch { /* only not remembered */ } }
  const lookUp = () => run(async () => {
    const n = await post<{ found: number; choose: number; missing: number; failed: number }>("/api/records/providers/look-up", { states })
    toast.success([`Found ${n.found}`, n.choose && `${n.choose} need you to choose`, n.missing && `${n.missing} aren't listed in ${states.join(" or ") || "it"}`,
      n.failed && `${n.failed} got no answer: try again`].filter(Boolean).join(". "))
  })

  if (!all) return <Loader2Icon className="m-auto animate-spin text-muted-foreground" />
  if (!all.length) return <p className="text-sm text-muted-foreground">No providers yet. They come with the records.</p>
  const open = all.filter((p) => !p.specialty && !p.choose?.length)
  const some = all.filter((p) => words.toLowerCase().split(/\s+/).every((w) => [p.name, p.role, p.specialty, p.npi, p.address, ...p.places].join(" ").toLowerCase().includes(w)))
  return (
    <div className="grid gap-3">
      {open.length > 0 && (
        <div className="grid gap-2 rounded-lg border bg-card p-3 text-sm">
          <p>
            {open.length === 1 ? "One provider has" : `${open.length} providers have`} no details yet. MedVault can get their NPI, specialty, office and phone from the US
            government&apos;s public list of providers. It sends their names and the states, and nothing about {person.name}. Pick <b>every</b> state your providers work in:
            all of them are searched together, and somebody who works in several is found once.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            {states.map((s) => (
              <Button key={s} size="sm" variant="secondary" disabled={busy} aria-label={`Remove ${s}`} onClick={() => choose(states.filter((x) => x !== s))}>{s} <XIcon /></Button>
            ))}
            {states.length < 6 && (
              <select value="" onChange={(e) => choose([...states, e.target.value])} aria-label="Add a state" className="h-8 rounded-lg border border-input bg-background px-2 text-sm">
                <option value="">{states.length ? "Add another state" : "Add a state"}</option>
                {STATES.filter((s) => !states.includes(s)).map((s) => <option key={s}>{s}</option>)}
              </select>
            )}
            <Button disabled={busy || (!states.length && open.some((p) => !p.npi))} onClick={lookUp}>
              {busy ? <Loader2Icon className="animate-spin" /> : <SearchIcon />} {busy ? "Working, this can take a minute" : "Look them up"}
            </Button>
          </div>
        </div>
      )}
      <Input value={words} onChange={(e) => setWords(e.target.value)} placeholder="Find a provider, specialty or hospital" aria-label="Find a provider" />
      <div className="grid items-start gap-2 md:grid-cols-2">
        {some.map((p) => <Card key={p.key} p={p} busy={busy} pick={(npi) => run(() => post("/api/records/providers", { key: p.key, npi }, "PUT"))}
          look={() => run(() => post("/api/records/providers/public", { key: p.key }))} />)}
      </div>
      {!some.length && <p className="text-sm text-muted-foreground">Nobody found.</p>}
      <p className="text-xs text-muted-foreground">Providers keep the public list up to date themselves, so an office or phone number in it can be old.</p>
    </div>
  )
}

const Out = ({ to, children }: { to: string; children: React.ReactNode }) => (
  <a href={to} target="_blank" rel="noopener noreferrer" className="underline decoration-muted-foreground/50 underline-offset-2 hover:decoration-foreground">{children}</a>
)

function Card({ p, busy, pick, look }: { p: Provider; busy: boolean; pick: (npi: string) => void; look: () => void }) {
  const [wide, setWide] = React.useState(false)
  const [typing, setTyping] = React.useState(false)
  const [npi, setNpi] = React.useState("")
  return (
    <div className={cn("grid gap-2 rounded-lg border bg-card p-3 text-sm", wide && "md:col-span-2")}>
      <div>
        <div className="flex flex-wrap items-center gap-2"><span className="font-medium break-words">{p.name}</span>{p.role && <Badge variant="secondary">{p.role}</Badge>}</div>
        {p.specialty && <p>{p.specialty}</p>}
        <p className="text-xs text-muted-foreground">
          {[p.places.join(", "), p.records > 0 && `in ${p.records.toLocaleString()} record${p.records === 1 ? "" : "s"}`, p.last && `last ${p.last}`].filter(Boolean).join(" · ")}
        </p>
      </div>
      {(p.address || p.phone || p.fax || p.npi) && (
        <div className="grid gap-1">
          {p.address && <p className="flex gap-2"><MapPinIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" /><Out to={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(p.address)}`}>{p.address}</Out></p>}
          {p.phone && <p className="flex gap-2"><PhoneIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" /><a href={`tel:${p.phone}`} className="hover:underline">{p.phone}</a></p>}
          {p.fax && <p className="flex gap-2"><PrinterIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />{p.fax} (fax)</p>}
          {p.npi && <p className="flex gap-2 tabular-nums"><ExternalLinkIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" /><span>NPI <Out to={`https://npiregistry.cms.hhs.gov/provider-view/${p.npi}`}>{p.npi}</Out>{p.license && ` · license ${p.license}`}</span></p>}
          {!!p.offices?.length && <details className="text-xs text-muted-foreground"><summary className="cursor-pointer">Other offices</summary>{p.offices.map((o) => <p key={o}>{o}</p>)}</details>}
        </div>
      )}
      {!!p.choose?.length && (
        <div className="grid gap-1.5">
          <p>{p.choose.length === 1 ? "Is this the one?" : "Several people have this name. Which one is it?"}</p>
          {p.choose.map((c) => (
            <button key={c.npi} disabled={busy} onClick={() => pick(c.npi)} className="rounded-lg border p-2 text-left hover:bg-accent disabled:opacity-50">
              <span className="font-medium">{c.listed_as}</span><span className="block text-xs text-muted-foreground">{[c.specialty, c.address].filter(Boolean).join(" · ")}</span>
            </button>
          ))}
          <Button size="sm" variant="ghost" className="justify-self-start" disabled={busy} onClick={() => pick("")}>None of these</Button>
        </div>
      )}
      {p.source === "name" && <p className="text-xs text-muted-foreground">Found by name{p.listed_as && `, as ${p.listed_as}`}. Check that the office is the right one.</p>}
      {typing ? (
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); setTyping(false); pick(npi.trim()) }}>
          <Input autoFocus value={npi} onChange={(e) => setNpi(e.target.value)} inputMode="numeric" maxLength={10} placeholder="Their NPI, 10 digits" aria-label="NPI" />
          <Button type="submit" size="sm" disabled={!/^\d{10}$/.test(npi.trim())}>Save</Button>
        </form>
      ) : (
        <div className="flex flex-wrap gap-1">
          {p.npi && <Button size="sm" variant={wide ? "secondary" : "outline"} aria-expanded={wide} onClick={() => setWide(!wide)}>Public record</Button>}
          {p.source === "name" && <Button size="sm" variant="ghost" disabled={busy} onClick={() => pick("")}>Not them</Button>}
          {p.source !== "hospital" && <Button size="sm" variant="ghost" disabled={busy} onClick={() => { setNpi(""); setTyping(true) }}>{p.npi ? "Change the NPI" : "I know the NPI"}</Button>}
        </div>
      )}
      {wide && p.npi && <Public p={p} busy={busy} look={look} />}
    </div>
  )
}
