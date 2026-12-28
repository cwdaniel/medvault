"use client"

// What a provider's pages on their hospitals' websites say, put together (medvault/records/pages.py).

import * as React from "react"
import { StarIcon, Trash2Icon } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import type { Profile, Provider } from "@/lib/records-api"

export const Out = ({ to, children }: { to: string; children: React.ReactNode }) => (
  <a href={to} target="_blank" rel="noopener noreferrer" className="underline decoration-muted-foreground/50 underline-offset-2 hover:decoration-foreground">{children}</a>
)
export const Part = ({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) => (
  <section className="grid content-start gap-1">
    <h4 className="font-semibold">{title}</h4>
    {children}
    {note && <p className="text-xs text-muted-foreground">{note}</p>}
  </section>
)

/** Their face, or their initials until there is a photo. */
export function Face({ p }: { p: Provider }) {
  if (p.profile?.photo) {
    // eslint-disable-next-line @next/next/no-img-element -- a small picture that came with the data; next/image would add nothing
    return <img src={p.profile.photo} alt={p.name} className="size-16 shrink-0 rounded-lg object-cover" />
  }
  const words = p.name.replace(/^dr\.?\s+/i, "").split(",")[0].split(/\s+/)
  return <div aria-hidden className="grid size-16 shrink-0 place-items-center rounded-lg bg-muted text-lg text-muted-foreground">{(words[0]?.[0] || "") + (words.length > 1 ? words[words.length - 1][0] : "")}</div>
}

export const Rating = ({ r }: { r: NonNullable<Profile["ratings"]>[number] }) => (
  <span className="inline-flex items-center gap-1"><StarIcon className="size-4 shrink-0 fill-current text-muted-foreground" /><b>{r.value}</b> of {r.of}{r.n > 0 && ` from ${r.n.toLocaleString()} patients`}, {r.site}</span>
)

const List = ({ title, rows }: { title: string; rows?: string[] }) => (
  rows?.length ? <Part title={title}>{rows.map((x) => <p key={x} className="break-words">{x}</p>)}</Part> : null
)

export function Pages({ x }: { x: Profile }) {
  const [all, setAll] = React.useState(false)
  const reviews = x.reviews || []
  return (
    <>
      {x.about?.map((a) => <p key={a} className="whitespace-pre-line">{a}</p>)}
      <div className="grid gap-4 sm:grid-cols-2">
        <List title="Training" rows={x.education} />
        <List title="Certifications" rows={x.certifications} />
        <List title="Position" rows={x.titles} />
        <List title="Specialties" rows={x.specialties} />
        <List title="Interests" rows={x.interests} />
        <List title="Languages" rows={x.languages} />
        <List title="Awards" rows={x.awards} />
        <List title="Offices" rows={x.offices} />
        {!!(x.phones?.length || x.emails?.length) && (
          <Part title="Contact">
            {x.phones?.map((n) => <p key={n}><a href={`tel:${n}`} className="hover:underline">{n}</a></p>)}
            {x.emails?.map((m) => <p key={m} className="break-all"><a href={`mailto:${m}`} className="hover:underline">{m}</a></p>)}
          </Part>
        )}
      </div>
      {!!(x.ratings?.length || reviews.length) && (
        <Part title="What patients say" note="From the hospital's own survey of its patients.">
          {x.ratings?.map((r) => <p key={r.site}><Rating r={r} /></p>)}
          {(all ? reviews : reviews.slice(0, 3)).map((r, i) => (
            <blockquote key={i} className="border-l-2 pl-3">
              <p>{r.text}</p><p className="text-xs text-muted-foreground">{[r.date, r.value > 0 && `${r.value} of 5`, r.site].filter(Boolean).join(" · ")}</p>
            </blockquote>
          ))}
          {reviews.length > 3 && <Button size="sm" variant="ghost" className="justify-self-start" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${reviews.length} reviews`}</Button>}
        </Part>
      )}
    </>
  )
}

/** Which pages those are, and another one by its address. */
export function Sources({ p, busy, page }: { p: Provider; busy: boolean; page: (what: { url?: string; drop?: string }) => void }) {
  const [url, setUrl] = React.useState("")
  return (
    <Part title="Their pages">
      {p.profile?.sources?.map((s) => (
        <p key={s.url} className="flex flex-wrap items-center gap-x-2">
          <Out to={s.url}>{s.site}</Out>
          <span className="text-xs text-muted-foreground">{s.by === "npi" ? "same NPI" : s.by === "link" ? "you added it" : "found by name: check that it's them"} · {s.day}</span>
          <Button size="icon-sm" variant="ghost" disabled={busy} aria-label={`Remove the page of ${s.site}`} onClick={() => page({ drop: s.url })}><Trash2Icon /></Button>
        </p>
      ))}
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); page({ url: url.trim() }); setUrl("") }}>
        <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="Paste the address of another page about them" aria-label="Address of a page about them" />
        <Button type="submit" size="sm" variant="outline" disabled={busy || !url.trim().startsWith("https://")}>Add</Button>
      </form>
    </Part>
  )
}
