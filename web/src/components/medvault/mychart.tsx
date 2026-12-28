"use client"

// Connecting a person to their MyChart (medvault/mychart/api.py). The password is typed on the hospital's own page.

import * as React from "react"
import { ExternalLinkIcon, LinkIcon, Loader2Icon, RefreshCwIcon, UnlinkIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { api, enc, isNotFound, post } from "@/lib/api"
import { cn } from "@/lib/utils"
import { MyChartSetup } from "./mychart-setup"
import { usePeople } from "./people"

type Link = {
  id: number; hospital: string; patient_name: string; message: string; synced_at: number | null
  status: "asking" | "fetching" | "done" | "error" | "signed out"
  /** it can be asked again without another sign-in */
  lasting: boolean
}
type State = {
  /** this server is registered with Epic */
  ready: boolean
  /** and so far with its test hospital */
  trying: boolean
  /** the hospital can't send the browser back here (no https): its last address gets pasted instead */
  paste: boolean
  return_url: string
  links: Link[]
}
type Back = { state: string; code: string; error: string }
/** what the dialog shows: the hospitals, the test hospital straight away, or registering with Epic */
type Show = "hospitals" | "try" | "setup"

const failed = (e: unknown) => { toast.error((e as Error).message) }
const fields = (q: URLSearchParams): Back => ({ state: q.get("state") || "", code: q.get("code") || "", error: q.get("error") || "" })

/** what the hospital sent along, if the browser has just come back from there; or "try" from the setup. Only once. */
function cameBack(): Back | "try" | null {
  if (!location.hash.startsWith("#mychart?")) return null
  const q = new URLSearchParams(location.hash.slice("#mychart?".length))
  history.replaceState(null, "", location.pathname + location.search)
  return q.has("try") ? "try" : fields(q)
}

export function MyChart({ connecting, setConnecting, reload }: { connecting: boolean; setConnecting: (open: boolean) => void; reload: () => void }) {
  const { me, person, pick } = usePeople()
  const [state, setState] = React.useState<State | null>(null)
  const [show, setShow] = React.useState<Show | null>(null)     // null: whatever fits
  const [removing, setRemoving] = React.useState<Link | null>(null)
  const [busy, setBusy] = React.useState(false)
  const load = React.useCallback(() => api<State>("/api/mychart").then(setState).catch(failed), [])
  React.useEffect(() => { void load() }, [load])

  const fetching = !!state?.links.some((l) => l.status === "fetching")
  React.useEffect(() => {
    if (!fetching) return
    const t = setInterval(load, 3000)
    return () => { clearInterval(t); reload() }       // it's done: show what came
  }, [fetching, load, reload])

  const finish = React.useCallback(async (back: Back) => {
    if (back.error || !back.code) throw new Error("MyChart didn't give MedVault permission. Nothing was connected.")
    try {
      const got = await post<{ person: number; hospital: string; question: string | null }>("/api/mychart/finish", { state: back.state, code: back.code })
      if (!got.question) toast.success(`Connected to ${got.hospital}. Getting the records now.`)
      if (got.person !== person.id) { pick(got.person); location.hash = "records" }
      else await load()
    } catch (e) { throw isNotFound(e) ? new Error("That sign-in has expired. Connect again.") : e }
  }, [person.id, pick, load])
  React.useEffect(() => {
    const back = cameBack()
    if (back === "try") queueMicrotask(() => { setShow("try"); setConnecting(true) })
    else if (back) finish(back).catch(failed)
  }, [finish, setConnecting])
  const open = (o: boolean) => { setConnecting(o); if (!o) { setShow(null); void load() } }
  const showing = show ?? (state?.ready || !me.server_owner ? "hospitals" : "setup")

  const act = async (what: () => Promise<unknown>) => {
    setBusy(true)
    try { await what() } catch (e) { failed(e) }
    await load()
    setBusy(false)
  }
  const look = (l: Link) => act(() => post(`/api/mychart/${l.id}/fetch`, {}))
  const remove = (l: Link, records: boolean) => act(async () => {
    await api(`/api/mychart/${l.id}?records=${records}`, { method: "DELETE" })
    setRemoving(null)
    reload()
  })

  return (
    <>
      {!!state?.links.length && (
        <div className="grid gap-2">
          {state.links.map((l) => (
            <div key={l.id} className={cn("flex flex-wrap items-center gap-2 rounded-lg border bg-card p-3 text-sm", l.status === "asking" && "border-flag/50 bg-flag/10")}>
              <LinkIcon className="size-4 text-muted-foreground" />
              <div className="grid min-w-48 flex-1 gap-0.5">
                <span className="font-medium break-words">{l.hospital}</span>
                <span className={cn("flex items-center gap-1.5 text-xs text-muted-foreground", (l.status === "error" || l.status === "signed out") && "text-destructive", l.status === "asking" && "text-sm text-foreground")}>
                  {l.status === "fetching" && <Loader2Icon className="size-3 animate-spin" />}
                  {l.message}{l.status === "done" && l.synced_at ? ` · ${new Date(l.synced_at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : ""}
                </span>
              </div>
              {l.status === "asking" ? (
                <>
                  <Button size="sm" disabled={busy} onClick={() => look(l)}>Yes, add them</Button>
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => remove(l, true)}>No, disconnect</Button>
                </>
              ) : (
                <>
                  {l.lasting && (l.status === "done" || l.status === "error")
                    ? <Button size="sm" variant="outline" disabled={busy} onClick={() => look(l)}><RefreshCwIcon /> Check now</Button>
                    : l.status !== "fetching" && <Button size="sm" variant="outline" onClick={() => setConnecting(true)}>Connect again</Button>}
                  <Button size="icon-sm" variant="ghost" aria-label={`Disconnect ${l.hospital}`} title="Disconnect" onClick={() => setRemoving(l)}><UnlinkIcon /></Button>
                </>
              )}
            </div>
          ))}
        </div>
      )}
      <Dialog open={connecting} onOpenChange={open}>
        {connecting && state && (showing === "setup"
          ? <MyChartSetup returnUrl={state.return_url} connect={() => { void load(); setShow("hospitals") }} />
          : <Connect key={showing} state={state} name={person.name} finish={finish} close={() => open(false)} trying={showing === "try"}
              setup={me.server_owner ? () => setShow("setup") : undefined} />)}
      </Dialog>
      <Dialog open={!!removing} onOpenChange={(o) => !o && setRemoving(null)}>
        {removing && (
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Disconnect {removing.hospital}?</DialogTitle>
              <DialogDescription>
                MedVault stops looking for new records and forgets its key. To take the permission back at the hospital too, remove
                MedVault from the linked apps in MyChart.
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <Button variant="destructive" disabled={busy} onClick={() => remove(removing, true)}>Delete its records too</Button>
              <Button disabled={busy} onClick={() => remove(removing, false)}>Keep the records</Button>
            </DialogFooter>
          </DialogContent>
        )}
      </Dialog>
    </>
  )
}

function Connect({ state, name, finish, close, trying, setup }: {
  state: State; name: string; finish: (back: Back) => Promise<void>; close: () => void
  /** straight to Epic's test hospital */
  trying: boolean
  setup?: () => void
}) {
  const [q, setQ] = React.useState("")
  const [found, setFound] = React.useState<{ hospitals: { id: string; name: string }[]; more: number } | null>(null)
  const [error, setError] = React.useState("")
  const [busy, setBusy] = React.useState("")
  const [url, setUrl] = React.useState("")          // of the hospital's sign-in, when its last address has to be pasted
  const [pasted, setPasted] = React.useState("")
  const usable = state.ready || trying
  React.useEffect(() => {
    if (!usable) return
    let now = true
    const t = setTimeout(() => api<NonNullable<typeof found>>(`/api/mychart/hospitals?q=${enc(q)}`)
      .then((f) => { if (now) { setFound(f); setError("") } }).catch((e) => { if (now) setError((e as Error).message) }), q ? 250 : 0)
    return () => { now = false; clearTimeout(t) }
  }, [q, usable])

  const connect = async (id: string) => {
    setBusy(id)
    try {
      const go = await post<{ url: string }>("/api/mychart/connect", { hospital: id, zone: Intl.DateTimeFormat().resolvedOptions().timeZone })
      if (!state.paste) { location.assign(go.url); return }
      setUrl(go.url)
    } catch (e) { failed(e) }
    setBusy("")
  }
  const done = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy("paste")
    try {
      if (!URL.canParse(pasted.trim())) throw new Error("Paste the whole address, starting with https://")
      await finish(fields(new URL(pasted.trim()).searchParams))
      close()
    } catch (e) { failed(e); setBusy("") }
  }

  if (!usable) {
    return (
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Connect MyChart</DialogTitle>
          <DialogDescription>
            This MedVault isn&apos;t registered with Epic, the company behind MyChart, yet. Whoever runs this server does that once: MedVault guides
            them through it when they press this same button. Until then, add the files you can download from MyChart.
          </DialogDescription>
        </DialogHeader>
      </DialogContent>
    )
  }
  if (url) {
    return (
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Sign in to MyChart</DialogTitle>
          <DialogDescription>It opens in a new tab, on the hospital&apos;s own page. MedVault doesn&apos;t see your password.</DialogDescription>
        </DialogHeader>
        <form className="grid gap-4 text-sm" onSubmit={done}>
          <Button nativeButton={false} className="justify-self-start" render={<a href={url} target="_blank" rel="noopener noreferrer" />}><ExternalLinkIcon /> Open the sign-in page</Button>
          <p>Sign in, pick {name} if it asks whose records to share, and allow access for as long as you can.</p>
          <p>
            At the end that tab shows an error such as &quot;This site can&apos;t provide a secure connection&quot;. That&apos;s expected, and you&apos;re
            nearly done: in its address bar, change <b>https</b> at the start to <b>http</b> and press Enter. MedVault opens and does the rest.
          </p>
          <p className="text-muted-foreground">If that doesn&apos;t work, for example on another device, copy the whole address of that page and paste it here:</p>
          <div className="grid gap-1.5">
            <Label htmlFor="mv-mychart-back">Address of that page</Label>
            <Input id="mv-mychart-back" value={pasted} onChange={(e) => setPasted(e.target.value)} autoComplete="off" placeholder={`${state.return_url}?code=`} />
          </div>
          <DialogFooter><Button type="submit" disabled={!pasted.trim() || !!busy}>{busy && <Loader2Icon className="animate-spin" />} Connect</Button></DialogFooter>
        </form>
      </DialogContent>
    )
  }
  return (
    <DialogContent className="sm:max-w-lg">
      <DialogHeader>
        <DialogTitle>Connect {name}&apos;s MyChart</DialogTitle>
        <DialogDescription>
          Pick the hospital. You sign in on its own MyChart page and choose whose records to share and for how long. The longest choice keeps new
          results coming by themselves.
        </DialogDescription>
      </DialogHeader>
      <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name of the hospital or clinic" aria-label="Name of the hospital or clinic" autoFocus autoComplete="off" />
      <div className="grid max-h-[45vh] content-start gap-1 overflow-auto">
        {error ? <p className="text-sm text-destructive">{error}</p> : !found ? <Loader2Icon className="m-4 animate-spin justify-self-center text-muted-foreground" /> : (
          <>
            {found.hospitals.filter((h) => !trying || h.id === "sandbox").map((h) => (
              <Button key={h.id} variant="ghost" className="h-auto justify-start py-2 text-left whitespace-normal" disabled={!!busy} onClick={() => connect(h.id)}>
                {busy === h.id && <Loader2Icon className="animate-spin" />}{h.name}
              </Button>
            ))}
            {found.more > 0 && !trying && <p className="px-2.5 py-1 text-xs text-muted-foreground">And {found.more} more. Type part of the name.</p>}
            {!found.hospitals.length && (
              <p className="p-2.5 text-sm text-muted-foreground">Not found. Try the name of the health system it belongs to, as MyChart&apos;s sign-in page shows it.</p>
            )}
          </>
        )}
      </div>
      {setup && <Button variant="link" className="justify-self-start px-0 text-muted-foreground" onClick={setup}>Registration with Epic</Button>}
    </DialogContent>
  )
}
