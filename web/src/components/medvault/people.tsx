"use client"

// Whose records are open. Everything below PeopleProvider is about one person and starts afresh when
// another one is picked; every request says who that is (see request() in lib/api.ts).

import * as React from "react"
import { ChevronsUpDownIcon, Loader2Icon, LogOutIcon, ScanLineIcon, UserPlusIcon, UsersIcon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { SidebarMenuButton } from "@/components/ui/sidebar"
import { api, post, setPerson } from "@/lib/api"

export type Person = { id: number; name: string; dob: string; mine: boolean; shared_by: string | null; reassigned_at: number | null }
type Me = { login: boolean; username: string | null; server_owner: boolean; profiles: Person[] }
type Share = { id: number; username: string; waiting: boolean }

type People = {
  me: Me
  person: Person
  pick: (id: number) => void
  reload: () => Promise<Me>
  manage: (what: "add" | "people") => void
}

const Ctx = React.createContext<People | null>(null)
export const usePeople = () => {
  const c = React.useContext(Ctx)
  if (!c) throw new Error("usePeople outside PeopleProvider")
  return c
}

const LAST = "mv-person"
// this tab's own person first, so two tabs can have two people open
const remembered = () => { try { return Number(sessionStorage.getItem(LAST) || localStorage.getItem(LAST)) } catch { return 0 } }
const remember = (id: number) => { try { sessionStorage.setItem(LAST, String(id)); localStorage.setItem(LAST, String(id)) } catch { /* private window */ } }

export async function signOut() {
  try { await post("/api/sign-out", {}) } catch (e) { toast.error((e as Error).message); return }
  location.assign(new URL("/login", location.origin))   // a page of the server, not of this app
}

export function PeopleProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = React.useState<Me | null>(null)
  const [open, setOpen] = React.useState<number | null>(null)
  const [dialog, setDialog] = React.useState<"add" | "people" | null>(null)
  const [failed, setFailed] = React.useState("")

  const show = React.useCallback((id: number | null) => { setPerson(id); if (id != null) remember(id); setOpen(id) }, [])
  const reload = React.useCallback(async () => { const m = await api<Me>("/api/me"); setMe(m); return m }, [])
  React.useEffect(() => {
    api<Me>("/api/me").then((m) => { setMe(m); show((m.profiles.find((p) => p.id === remembered()) ?? m.profiles[0])?.id ?? null) })
      .catch((e) => setFailed((e as Error).message))
  }, [show])

  const pick = React.useCallback((id: number) => {
    history.replaceState(null, "", location.pathname + location.search)   // the address may name the last person's scan
    show(id)
  }, [show])

  const added = async (id: number) => { await reload(); setDialog(null); pick(id) }

  if (!me) return <div className="p-6 text-center text-sm text-muted-foreground">{failed ? `MedVault isn't answering: ${failed}` : "Loading…"}</div>
  const person = me.profiles.find((p) => p.id === open)
  if (!person) return (
    <div className="flex min-h-svh items-center justify-center"><div className="grid w-full max-w-sm gap-5 p-6">
      <div className="flex items-center gap-2 text-xl font-semibold"><ScanLineIcon className="size-6 text-info" /><span>Med<span className="text-info">Vault</span></span></div>
      <div className="grid gap-1">
        <h1 className="text-lg font-semibold">Who is this for?</h1>
        <p className="text-sm text-muted-foreground">Add yourself, or someone you look after. You can add more people later.</p>
      </div>
      <AddPerson onAdded={added} />
      {me.login && <button className="justify-self-start text-sm text-muted-foreground underline" onClick={signOut}>Sign out {me.username}</button>}
    </div></div>
  )
  return (
    <Ctx.Provider value={{ me, person, pick, reload, manage: setDialog }}>
      <React.Fragment key={person.id}>{children}</React.Fragment>
      <Dialog open={dialog !== null} onOpenChange={(o) => !o && setDialog(null)}>
        <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-lg">
          {dialog === "add" ? (
            <>
              <DialogHeader>
                <DialogTitle>Add a person</DialogTitle>
                <DialogDescription>Their scans, health info, chats and reports are kept apart from everyone else&apos;s.</DialogDescription>
              </DialogHeader>
              <AddPerson onAdded={added} />
            </>
          ) : <ManagePeople onGone={async (id) => {
            const left = (await reload()).profiles
            if (id !== open) return
            setDialog(null)
            if (left.length) pick(left[0].id)
            else show(null)
          }} />}
        </DialogContent>
      </Dialog>
    </Ctx.Provider>
  )
}

function AddPerson({ onAdded }: { onAdded: (id: number) => Promise<void> }) {
  const [name, setName] = React.useState("")
  const [dob, setDob] = React.useState("")
  const [busy, setBusy] = React.useState(false)
  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    try { await onAdded((await post<{ id: number }>("/api/profiles", { name, dob })).id) }
    catch (e) { toast.error((e as Error).message) }
    finally { setBusy(false) }
  }
  return (
    <form className="grid gap-4" onSubmit={save}>
      <div className="grid gap-1.5"><Label htmlFor="person-name">Name</Label>
        <Input id="person-name" value={name} onChange={(e) => setName(e.target.value)} autoFocus autoComplete="off" /></div>
      <div className="grid gap-1.5"><Label htmlFor="person-dob">Date of birth <span className="font-normal text-muted-foreground">(optional)</span></Label>
        <Input id="person-dob" type="date" value={dob} onChange={(e) => setDob(e.target.value)} />
        <p className="text-xs text-muted-foreground">Used to notice when a disc holds someone else&apos;s scans.</p></div>
      <Button type="submit" disabled={busy || !name.trim()}>Add</Button>
    </form>
  )
}

/** the menu at the top of the sidebar */
export function PersonSwitcher() {
  const { me, person, pick, manage } = usePeople()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<SidebarMenuButton size="lg" className="border" aria-label={`Open person: ${person.name}`} />}>
        <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-info/15 text-sm font-semibold text-info">{[...person.name][0]?.toUpperCase()}</span>
        <span className="truncate font-medium">{person.name}</span>
        <ChevronsUpDownIcon className="ml-auto text-muted-foreground" />
      </DropdownMenuTrigger>
      <DropdownMenuContent>
        <DropdownMenuRadioGroup value={person.id} onValueChange={(id) => id !== person.id && pick(id as number)}>
          {me.profiles.map((p) => (
            <DropdownMenuRadioItem key={p.id} value={p.id} closeOnClick>
              <span className="truncate">{p.name}</span>
              {p.shared_by && <span className="truncate text-xs text-muted-foreground">from {p.shared_by}</span>}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => manage("add")}><UserPlusIcon /> Add a person</DropdownMenuItem>
        <DropdownMenuItem onClick={() => manage("people")}><UsersIcon /> Manage people</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** who is signed in, at the bottom of the sidebar */
export function Account() {
  const { me } = usePeople()
  if (!me.login) return null
  return (
    <div className="flex items-center gap-2 border-t px-2 pt-2 text-sm">
      <span className="truncate text-muted-foreground">Signed in as <span className="text-foreground">{me.username}</span></span>
      <Button size="sm" variant="ghost" className="ml-auto shrink-0" onClick={signOut}><LogOutIcon /> Sign out</Button>
    </div>
  )
}

function ManagePeople({ onGone }: { onGone: (id: number) => Promise<void> }) {
  const { me, person } = usePeople()
  const [sel, setSel] = React.useState(person.id)
  const p = me.profiles.find((x) => x.id === sel) ?? person
  return (
    <>
      <DialogHeader>
        <DialogTitle>Manage people</DialogTitle>
        <DialogDescription>Pick someone to rename, share or delete.</DialogDescription>
      </DialogHeader>
      <div className="flex flex-wrap gap-2">
        {me.profiles.map((x) => (
          <Button key={x.id} size="sm" variant={x.id === p.id ? "default" : "outline"} aria-pressed={x.id === p.id} onClick={() => setSel(x.id)}>{x.name}</Button>
        ))}
      </div>
      <ManagePerson key={p.id} p={p} onGone={onGone} />
    </>
  )
}

function ManagePerson({ p, onGone }: { p: Person; onGone: (id: number) => Promise<void> }) {
  const { me, reload } = usePeople()
  const url = `/api/profiles/${p.id}`
  const [name, setName] = React.useState(p.name)
  const [shares, setShares] = React.useState<Share[]>([])
  const [username, setUsername] = React.useState("")
  const [typed, setTyped] = React.useState("")
  const [busy, setBusy] = React.useState("")
  const sharing = me.login && p.mine
  const load = React.useCallback(() => api<Share[]>(`${url}/shares`).then(setShares).catch((e) => toast.error((e as Error).message)), [url])
  React.useEffect(() => { if (sharing) void load() }, [sharing, load])

  const run = async (what: string, f: () => Promise<unknown>) => {
    setBusy(what)
    try { await f() } catch (e) { toast.error((e as Error).message) } finally { setBusy("") }
  }
  const share = () => run("share", async () => {
    const r = await post<{ waiting: boolean }>(`${url}/shares`, { username })
    toast.success(r.waiting ? `${username} can open this after signing in for the first time` : `Shared with ${username}`)
    setUsername(""); await load()
  })
  const heading = "text-sm font-medium"
  return (
    <div className="grid gap-5">
      <form className="grid gap-1.5" onSubmit={(e) => { e.preventDefault(); void run("name", async () => { await post(url, { name }, "PUT"); await reload(); toast.success("Saved") }) }}>
        <Label htmlFor="rename">Name</Label>
        <div className="flex gap-2">
          <Input id="rename" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          <Button type="submit" variant="outline" disabled={!!busy || !name.trim() || name === p.name}>Save</Button>
        </div>
      </form>

      {p.reassigned_at != null && (
        <p className="text-xs text-muted-foreground">Given to another login from the server on {new Date(p.reassigned_at * 1000).toLocaleDateString()}.</p>
      )}

      {sharing && (
        <section className="grid gap-2">
          <h3 className={heading}>Who else can open {p.name}</h3>
          <p className="text-xs text-muted-foreground">They can see and change everything here. Only you can share or delete {p.name}.</p>
          {shares.map((s) => (
            <div key={s.id} className="flex items-center gap-2 rounded-md border px-3 py-1.5 text-sm">
              <span className="truncate">{s.username}</span>
              {s.waiting && <span className="text-xs text-muted-foreground">hasn&apos;t signed in yet</span>}
              <span className="ml-auto flex gap-1">
                {!s.waiting && <Button size="sm" variant="ghost" disabled={!!busy} title={`Make ${s.username} the one who shares and deletes. You keep access.`}
                  onClick={() => run("hand", async () => { await post(`${url}/hand-over`, { share_id: s.id }); await reload(); toast.success(`${s.username} is in charge of ${p.name} now`) })}>Hand over</Button>}
                <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => run("unshare", async () => { await api(`${url}/shares/${s.id}`, { method: "DELETE" }); await load() })}>Remove</Button>
              </span>
            </div>
          ))}
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void share() }}>
            <Input value={username} onChange={(e) => setUsername(e.target.value)} placeholder="Their MedVault username" aria-label="Username to share with" autoComplete="off" />
            <Button type="submit" variant="outline" disabled={!!busy || !username.trim()}>Share</Button>
          </form>
        </section>
      )}

      {p.mine ? (
        <section className="grid gap-2">
          <h3 className={heading}>Delete {p.name}</h3>
          <p className="text-xs text-muted-foreground">
            Deletes their scans, health info, chats and reports for good. If this MedVault is older than its profiles, the copy it made
            back then (medvault-before-profiles.db, in the data folder) still holds what was there at that time.
          </p>
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void run("delete", async () => { await post(url, { name: typed }, "DELETE"); toast.success(`${p.name} was deleted`); await onGone(p.id) }) }}>
            <Input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={`Type ${p.name} to delete`} aria-label={`Type ${p.name} to delete`} autoComplete="off" />
            <Button type="submit" variant="destructive" disabled={!!busy || typed !== p.name}>
              {busy === "delete" ? <><Loader2Icon className="animate-spin" /> Deleting…</> : "Delete"}
            </Button>
          </form>
        </section>
      ) : (
        <section className="flex items-center justify-between gap-2 text-sm">
          <span className="text-muted-foreground">{p.shared_by ? `Shared with you by ${p.shared_by}.` : "Shared with you."}</span>
          <Button size="sm" variant="outline" disabled={!!busy} onClick={() => run("leave", async () => { await post(`${url}/leave`, {}); await onGone(p.id) })}>Remove from my list</Button>
        </section>
      )}
    </div>
  )
}
