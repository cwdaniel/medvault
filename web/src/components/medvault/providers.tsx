"use client"

// Who the doctors in the health records are: NPI, specialty, office and phone (medvault/records/providers.py). The hospital says
// so where it may; for the others there is a button that asks the US government's public list of providers.

import * as React from "react"
import { ExternalLinkIcon, GraduationCapIcon, ImagesIcon, Loader2Icon, MailIcon, MapPinIcon, PhoneIcon, PrinterIcon, SearchIcon, XIcon } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { api, post } from "@/lib/api"
import { KIND, type HealthRecord, type Provider, type RecordKind } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { usePeople } from "./people"
import { Face, Out, Rating } from "./provider-pages"
import { About, month } from "./provider-public"
import { Sites } from "./provider-sites"

const STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA PR RI SC SD TN TX UT "
  + "VT VA WA WV WI WY").split(" ")
const failed = (e: unknown) => { toast.error((e as Error).message) }
type Told = { found: number; choose: number; missing: number; failed: number }
type Far = { running: boolean; done: number; of: number }
type Show = (some: HealthRecord[]) => React.ReactNode

function States({ states, choose, busy }: { states: string[]; choose: (some: string[]) => void; busy: boolean }) {
  return (
    <>
      {states.map((s) => (
        <Button key={s} type="button" size="sm" variant="secondary" disabled={busy} aria-label={`Remove ${s}`} onClick={() => choose(states.filter((x) => x !== s))}>{s} <XIcon /></Button>
      ))}
      {states.length < 6 && (
        <select value="" onChange={(e) => choose([...states, e.target.value])} aria-label="Add a state" className="h-8 rounded-lg border border-input bg-background px-2 text-sm">
          <option value="">{states.length ? "Add another state" : "Add a state"}</option>
          {STATES.filter((s) => !states.includes(s)).map((s) => <option key={s}>{s}</option>)}
        </select>
      )}
    </>
  )
}

/** find: a name to start with */
export function Providers({ find = "", records, show }: { find?: string; records: HealthRecord[]; show: Show }) {
  const { person } = usePeople()
  const [all, setAll] = React.useState<Provider[] | null>(null)
  const [states, setStates] = React.useState<string[]>(() => {      // the ones of last time
    try { return JSON.parse(localStorage.getItem("mv-provider-states") || "[]") } catch { return [] }
  })
  const [words, setWords] = React.useState(find)
  const [busy, setBusy] = React.useState(false)
  const load = React.useCallback(() => api<Provider[]>("/api/records/providers").then(setAll).catch(failed), [])
  React.useEffect(() => { void load() }, [load])
  const [sites, setSites] = React.useState(0)      // how many hospitals' websites there are to look on
  const [far, setFar] = React.useState<Far | null>(null)       // getting everybody's pages; it goes on without this screen
  const ask = React.useCallback(() => api<Far>("/api/records/providers/pages").then((f) => setFar(f.running ? f : null)).catch(() => setFar(null)), [])
  React.useEffect(() => { void ask() }, [ask])
  React.useEffect(() => {
    if (!far) return
    const t = setTimeout(() => { void ask(); void load() }, 6000)
    return () => clearTimeout(t)
  }, [far, ask, load])

  const run = async (what: () => Promise<unknown>) => {
    setBusy(true)
    try { await what(); await load() } catch (e) { failed(e) } finally { setBusy(false) }
  }
  const choose = (some: string[]) => { setStates(some); try { localStorage.setItem("mv-provider-states", JSON.stringify(some)) } catch { /* only not remembered */ } }
  const lookUp = () => run(async () => {
    const n = await post<Told>("/api/records/providers/look-up", { states })
    toast.success([`Found ${n.found}`, n.choose && `${n.choose} need you to choose`, n.missing && `${n.missing} aren't listed in ${states.join(" or ") || "it"}`,
      n.failed && `${n.failed} got no answer: try again`].filter(Boolean).join(". "))
  })

  const lookUpOne = (p: Provider, name: string) => run(async () => {
    const n = await post<Told>("/api/records/providers/look-up", { states, key: p.key, name })
    if (n.found) toast.success("Found. Check that the office is the right one.")
    else if (n.choose) toast.info("Pick the right one on the card.")
    else toast.error(`Nobody called ${name} is listed in ${states.join(" or ")}. Try another spelling or state.`)
  })

  const lookAt = (p: Provider) => run(async () => {
    const r = await post<{ found: number; npi: string }>("/api/records/providers/pages", { key: p.key }).catch((e) => { failed(e); return { found: 0, npi: p.npi } })
    if (r.npi) await post("/api/records/providers/public", { key: p.key })
    else if (!r.found) toast.info(`${sites ? `None of the hospital websites you added has a page for ${p.name}.` : "Add the website of their hospital first."} If you know their page, paste its address.`)
  })
  const everybody = () => run(async () => { await post("/api/records/providers/pages", {}); await ask() })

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
            <States states={states} choose={choose} busy={busy} />
            <Button disabled={busy || (!states.length && open.some((p) => !p.npi))} onClick={lookUp}>
              {busy ? <Loader2Icon className="animate-spin" /> : <SearchIcon />} {busy ? "Working, this can take a minute" : "Look them up"}
            </Button>
          </div>
        </div>
      )}
      <Sites changed={setSites} />
      <div className="flex flex-wrap items-center gap-2">
        <Input className="min-w-48 flex-1" value={words} onChange={(e) => setWords(e.target.value)} placeholder="Find a provider, specialty or hospital" aria-label="Find a provider" />
        <Button variant="outline" disabled={busy || !!far || !sites} title={sites ? undefined : "Add a hospital's website first"} onClick={everybody}>{far ? <Loader2Icon className="animate-spin" /> : <ImagesIcon />} {far ? far.of ? `Getting photos, ${far.done} of ${far.of}` : "Looking for their pages" : "Get everybody's photo"}</Button>
      </div>
      {far && <p className="text-xs text-muted-foreground">The hospitals&apos; websites ask programs to go slowly, so this can take a while. You can close this page; it goes on as long as MedVault runs.</p>}
      <div className="grid items-start gap-2 md:grid-cols-2">
        {some.map((p) => <Card key={p.key} p={p} busy={busy} pick={(npi) => run(() => post("/api/records/providers", { key: p.key, npi }, "PUT"))}
          look={() => lookAt(p)} page={(what) => run(() => post("/api/records/providers/pages", { key: p.key, ...what }))} records={records} show={show}
          find={{ states, choose, go: (name) => lookUpOne(p, name) }} />)}
      </div>
      {!some.length && <p className="text-sm text-muted-foreground">Nobody found.</p>}
      <p className="text-xs text-muted-foreground">Providers keep the public list up to date themselves, so an office or phone number in it can be old.</p>
    </div>
  )
}

function Card({ p, busy, pick, look, page, records, show, find }: {
  p: Provider; busy: boolean; pick: (npi: string) => void; look: () => void; page: (what: { url?: string; drop?: string }) => void; records: HealthRecord[]; show: Show
  find: { states: string[]; choose: (some: string[]) => void; go: (name: string) => void }
}) {
  const [shown, setShown] = React.useState<"" | "records" | "public">("")
  const [asking, setAsking] = React.useState<"" | "npi" | "name">("")
  const [text, setText] = React.useState("")
  const wide = !!shown
  const t = p.public?.training, since = p.public?.since || p.since
  const ask = (what: "npi" | "name", start: string) => { setText(start); setAsking(what) }
  const toggle = (what: "records" | "public") => setShown(shown === what ? "" : what)
  return (
    <div className={cn("grid gap-2 rounded-lg border bg-card p-3 text-sm", wide && "md:col-span-2")}>
      <div className="flex gap-3">
        <Face p={p} />
        <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2"><span className="font-medium break-words">{p.name}</span>{p.role && <Badge variant="secondary">{p.role}</Badge>}</div>
        {(p.specialty || p.profile?.specialties) && <p>{p.specialty || p.profile!.specialties!.join(", ")}</p>}
        {p.profile?.ratings?.slice(0, 2).map((r) => <p key={r.site}><Rating r={r} /></p>)}
        {(!!t?.year || since) && (
          <p className="flex gap-2"><GraduationCapIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
            {[t?.year && `Graduated in ${t.year}${t.school ? `, ${t.school}` : ""}`, since && `NPI since ${month(since)}`].filter(Boolean).join(" · ")}</p>
        )}
        <p className="text-xs text-muted-foreground">
          {[p.places.join(", "), p.records > 0 && `in ${p.records.toLocaleString()} record${p.records === 1 ? "" : "s"}`, p.last && `last ${p.last}`].filter(Boolean).join(" · ")}
        </p>
        </div>
      </div>
      {(p.address || p.phone || p.fax || p.npi || p.profile?.emails) && (
        <div className="grid gap-1">
          {p.address && <p className="flex gap-2"><MapPinIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" /><Out to={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(p.address)}`}>{p.address}</Out></p>}
          {p.phone && <p className="flex gap-2"><PhoneIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" /><a href={`tel:${p.phone}`} className="hover:underline">{p.phone}</a></p>}
          {p.profile?.emails?.map((m) => <p key={m} className="flex gap-2"><MailIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" /><a href={`mailto:${m}`} className="break-all hover:underline">{m}</a></p>)}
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
              <span className="font-medium">{c.listed_as}</span><span className="block text-xs text-muted-foreground">{[c.specialty, c.address, c.since && `NPI since ${month(c.since)}`].filter(Boolean).join(" · ")}</span>
            </button>
          ))}
          <Button size="sm" variant="ghost" className="justify-self-start" disabled={busy} onClick={() => pick("")}>None of these</Button>
        </div>
      )}
      {p.source === "name" && <p className="text-xs text-muted-foreground">Found by name{p.listed_as && `, as ${p.listed_as}`}. Check that the office is the right one.</p>}
      {asking === "npi" ? (
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); setAsking(""); pick(text.trim()) }}>
          <Input autoFocus value={text} onChange={(e) => setText(e.target.value)} inputMode="numeric" maxLength={10} placeholder="Their NPI, 10 digits" aria-label="NPI" />
          <Button type="submit" size="sm" disabled={!/^\d{10}$/.test(text.trim())}>Save</Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setAsking("")}>Cancel</Button>
        </form>
      ) : asking === "name" ? (
        <form className="grid gap-2 rounded-lg border p-2.5" onSubmit={(e) => { e.preventDefault(); setAsking(""); find.go(text.trim()) }}>
          <Input autoFocus value={text} onChange={(e) => setText(e.target.value)} maxLength={200} placeholder="First and last name" aria-label="Name to look up" />
          <div className="flex flex-wrap items-center gap-2">
            <States states={find.states} choose={find.choose} busy={busy} />
            <Button type="submit" size="sm" disabled={busy || !find.states.length || !/\S\s+\S/.test(text.trim())}><SearchIcon /> Look up</Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setAsking("")}>Cancel</Button>
          </div>
          <p className="text-xs text-muted-foreground">Asks the US government&apos;s public list for this name in these states. Not found? Try the full first name, or a former last name.</p>
        </form>
      ) : (
        <div className="flex flex-wrap gap-1">
          {p.ids.length > 0 && <Button size="sm" variant={shown === "records" ? "secondary" : "outline"} aria-expanded={shown === "records"} onClick={() => toggle("records")}>Visits and notes</Button>}
          <Button size="sm" variant={shown === "public" ? "secondary" : "outline"} aria-expanded={shown === "public"} onClick={() => toggle("public")}>About them</Button>
          {p.source !== "hospital" && p.source !== "picked" && <Button size="sm" variant={p.npi ? "ghost" : "outline"} disabled={busy} onClick={() => ask("name", p.name)}>{busy ? <Loader2Icon className="animate-spin" /> : <SearchIcon />} {p.npi ? "Look up again" : "Look up the NPI"}</Button>}
          {p.source === "name" && <Button size="sm" variant="ghost" disabled={busy} onClick={() => pick("")}>Not them</Button>}
          {p.source !== "hospital" && <Button size="sm" variant="ghost" disabled={busy} onClick={() => ask("npi", "")}>{p.npi ? "Change the NPI" : "I know the NPI"}</Button>}
        </div>
      )}
      {shown === "records" && <Seen p={p} records={records} show={show} />}
      {shown === "public" && <About p={p} busy={busy} look={look} page={page} />}
    </div>
  )
}

/** Everything in the health records with this one provider's name on it. */
function Seen({ p, records, show }: { p: Provider; records: HealthRecord[]; show: Show }) {
  const mine = React.useMemo(() => { const ids = new Set(p.ids); return records.filter((r) => ids.has(r.id)) }, [p.ids, records])
  const n = (k: RecordKind) => mine.filter((r) => r.kind === k).length
  const talks = n("visit") + n("note")
  const [kind, setKind] = React.useState<"" | "talks" | RecordKind>(talks ? "talks" : "")
  const some = mine.filter((r) => !kind || (kind === "talks" ? r.kind === "visit" || r.kind === "note" : r.kind === kind))
  const pickers: ["" | "talks" | RecordKind, string, number][] = [["talks", "Visits and notes", talks],
    ...(Object.keys(KIND) as RecordKind[]).map((k): [RecordKind, string, number] => [k, KIND[k], n(k)]), ["", "All", mine.length]]
  return (
    <div className="grid gap-3 border-t pt-3">
      <div className="flex flex-wrap gap-1">
        {pickers.filter(([, , many]) => many > 0).map(([k, name, many]) => (
          <Button key={k} size="sm" variant={kind === k ? "secondary" : "ghost"} aria-pressed={kind === k} onClick={() => setKind(k)}>{name} <span className="text-muted-foreground tabular-nums">{many.toLocaleString()}</span></Button>
        ))}
      </div>
      <div className="grid max-h-[60vh] gap-2 overflow-auto">{show(some)}</div>
      <p className="text-xs text-muted-foreground">What the hospitals sent with this provider&apos;s name on it. Press one to read all of it.</p>
    </div>
  )
}
