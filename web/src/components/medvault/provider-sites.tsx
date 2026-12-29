"use client"

// The websites of hospitals that MedVault looks for providers on (medvault/records/sites.py). Any hospital's address will do.

import * as React from "react"
import { Loader2Icon, PlusIcon, Trash2Icon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { api, enc, post } from "@/lib/api"
import { Out } from "./provider-pages"

type Site = { name: string; url: string; count: number; search: boolean }
type Known = { sites: Site[]; suggested: { name: string; url: string }[] }
const URL = "/api/records/providers/sites"
const failed = (e: unknown) => { toast.error((e as Error).message, { duration: 12000 }) }

export function Sites({ changed }: { changed: (n: number) => void }) {
  const [known, setKnown] = React.useState<Known | null>(null)
  const [text, setText] = React.useState("")
  const [busy, setBusy] = React.useState("")
  const load = React.useCallback(() => api<Known>(URL).then((k) => { setKnown(k); changed(k.sites.length) }).catch(failed), [changed])
  React.useEffect(() => { void load() }, [load])

  const add = async (url: string, name = "") => {
    setBusy(url)
    try {
      const s = await post<Site & { yours: number }>(URL, { url, name })
      toast.success(s.search ? `${s.name} added. MedVault uses the search on its website.`
        : `${s.name} added. ${s.yours ? `${s.yours} of your providers ${s.yours === 1 ? "is" : "are"} on its website.` : "None of your providers are on its website."}`)
      setText("")
      await load()
    } catch (e) { failed(e) } finally { setBusy("") }
  }
  const remove = (s: Site) => api(`${URL}?url=${enc(s.url)}`, { method: "DELETE" }).then(load).catch(failed)

  if (!known) return null
  return (
    <section className="grid gap-2 rounded-lg border bg-card p-3 text-sm">
      <h3 className="font-semibold">Hospital websites</h3>
      <p className="text-muted-foreground">Photos, training, offices and reviews come from the websites of the hospitals your providers work at. Add each one by its address.</p>
      {known.sites.map((s) => (
        <p key={s.url} className="flex flex-wrap items-center gap-x-2">
          <Out to={s.url}>{s.name}</Out>
          <span className="text-xs text-muted-foreground">{s.search ? "searched by name" : `${s.count.toLocaleString()} people listed`}</span>
          <Button size="icon-sm" variant="ghost" disabled={!!busy} aria-label={`Remove ${s.name}`} onClick={() => remove(s)}><Trash2Icon /></Button>
        </p>
      ))}
      {known.suggested.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-muted-foreground">From your MyChart:</span>
          {known.suggested.map((s) => (
            <Button key={s.url} size="sm" variant="outline" disabled={!!busy} onClick={() => add(s.url, s.name)}>{busy === s.url ? <Loader2Icon className="animate-spin" /> : <PlusIcon />} {s.name}</Button>
          ))}
        </div>
      )}
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void add(text.trim()) }}>
        <Input className="min-w-0 flex-1" value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} disabled={!!busy} placeholder="www.hospital.org" aria-label="Address of a hospital's website" />
        <Button type="submit" variant="outline" disabled={!!busy || !text.trim()}>{busy && <Loader2Icon className="animate-spin" />} Add</Button>
      </form>
      {busy && <p className="text-xs text-muted-foreground">Looking for its list of doctors. This can take up to a minute.</p>}
    </section>
  )
}
