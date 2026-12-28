"use client"

// What public sources say about one provider (medvault/records/public.py). They are asked when somebody presses the button for this one.

import * as React from "react"
import { CircleAlertIcon, Loader2Icon, SearchIcon } from "lucide-react"
import { Button } from "@/components/ui/button"
import type { Provider, PublicRecord } from "@/lib/records-api"

// where a state shows when somebody was licensed; the others are found through docinfo.org
const BOARDS: Record<string, [string, string]> = {
  IN: ["Indiana", "https://mylicense.in.gov/everification/"], KY: ["Kentucky", "https://web1.ky.gov/GenSearch/LicenseSearch.aspx?AGY=5"], OH: ["Ohio", "https://elicense.ohio.gov/oh_verifylicense"],
}

/** "April 2019" */
export const month = (day: string) => new Date(`${day.slice(0, 7)}-15T12:00`).toLocaleDateString("en-US", { month: "long", year: "numeric" })
const usd = (n: number) => n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 })
const plain = (n: number) => n.toLocaleString()

const Out = ({ to, children }: { to: string; children: React.ReactNode }) => (
  <a href={to} target="_blank" rel="noopener noreferrer" className="underline decoration-muted-foreground/50 underline-offset-2 hover:decoration-foreground">{children}</a>
)
const Part = ({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) => (
  <section className="grid content-start gap-1">
    <h4 className="font-semibold">{title}</h4>
    {children}
    {note && <p className="text-xs text-muted-foreground">{note}</p>}
  </section>
)
const Most = ({ rows, show }: { rows: { name: string; n: number }[]; show: (n: number) => string }) => (
  <ul className="grid gap-0.5">
    {rows.map((r) => <li key={r.name} className="flex justify-between gap-3"><span className="min-w-0 break-words">{r.name}</span><span className="shrink-0 tabular-nums text-muted-foreground">{show(r.n)}</span></li>)}
  </ul>
)

export function Public({ p, busy, look }: { p: Provider; busy: boolean; look: () => void }) {
  const x = p.public
  return (
    <div className="grid gap-4 border-t pt-3">
      {!x ? (
        <div className="grid justify-items-start gap-2">
          <p>
            MedVault can ask public sources about {p.name}: when and where they graduated, money from drug and device companies, research grants, clinical trials, hospitals, what they do and prescribe most
            under Medicare, and sanctions. They get the provider&apos;s NPI, or name and city or state, and nothing about you.
          </p>
          <Button size="sm" disabled={busy} onClick={look}>{busy ? <Loader2Icon className="animate-spin" /> : <SearchIcon />} {busy ? "Asking, up to a minute the first time" : "Ask them"}</Button>
        </div>
      ) : <Found p={p} x={x} busy={busy} look={look} />}
      <Elsewhere p={p} />
    </div>
  )
}

function Found({ p, x, busy, look }: { p: Provider; x: PublicRecord; busy: boolean; look: () => void }) {
  const t = x.training, years = t?.year ? Number(x.day.slice(0, 4)) - t.year : 0
  const paid = x.payments, by = "Found by name, so some can be a namesake's."
  return (
    <>
      {p.source === "name" && (
        <p className="flex gap-2 rounded-lg bg-flag/10 p-2.5"><CircleAlertIcon className="mt-0.5 size-4 shrink-0 text-flag" />This is about the provider with NPI {p.npi}, who was found by name. Make sure that is the right one before you rely on it.</p>
      )}
      {x.excluded?.since ? (
        <p className="flex gap-2 rounded-lg bg-flag/10 p-2.5"><CircleAlertIcon className="mt-0.5 size-4 shrink-0 text-flag" /><span>This NPI has been on the federal exclusion list since {x.excluded.since}: they may not be paid by Medicare or Medicaid.
          Check it <Out to="https://exclusions.oig.hhs.gov/">on the official page</Out>.</span></p>
      ) : x.excluded && <p>Not on the federal exclusion list, which names those barred from Medicare and Medicaid.</p>}
      <div className="grid gap-4 sm:grid-cols-2">
        <Part title="How long they have been at it" note="Doctors train in a hospital for three to seven years or more after medical school before they work on their own. New ones get their NPI when that starts; it has only existed since 2005.">
          {t?.year ? <p>Graduated in <b>{t.year}</b>, {years > 1 ? `about ${years} years ago` : "very recently"}{t.school && `, from ${t.school}`}</p>
            : <p>Medicare&apos;s list of clinicians doesn&apos;t say when they graduated. Somebody very new, or who doesn&apos;t work for Medicare, isn&apos;t on it.</p>}
          {x.since && <p>NPI since {month(x.since)}</p>}
          <Licenses p={p} />
        </Part>
        {!!t?.groups.length && <Part title="Practice">{t.groups.map((g) => <p key={g}>{g}</p>)}{t.video && <p className="text-muted-foreground">Sees patients by video</p>}</Part>}
        {paid && (
          <Part title="Money from companies" note={`Drug and device companies have to report what they give, down to a lunch. Most doctors get some, and it doesn't mean anything is wrong. ${paid.years}.`}>
            <p>{paid.general.total ? <><b>{usd(paid.general.total)}</b> for meals, talks, consulting and the like</> : "Nothing reported for meals, talks or consulting"}</p>
            <Most rows={paid.general.from} show={usd} />
          </Part>
        )}
        {x.last_payments && (
          <Part title={`What it was for in ${x.last_payments.year}`}>
            <Most rows={x.last_payments.kinds} show={usd} />
            {x.last_payments.about.length > 0 && <p className="text-muted-foreground">About: {x.last_payments.about.map((a) => a.name).join(", ")}</p>}
          </Part>
        )}
        {!!paid?.research.total && (
          <Part title="Research paid by companies" note="Mostly paid to the hospital for a study this provider leads.">
            <p><b>{usd(paid.research.total)}</b>, {paid.years}</p>
            <Most rows={paid.research.from} show={usd} />
          </Part>
        )}
        {!!x.ownership?.length && (
          <Part title="Owns part of a company">{x.ownership.map((o, i) => <p key={i}>{o.company}{o.value > 0 && `, worth ${usd(o.value)}`}{o.terms && ` (${o.terms.toLowerCase()})`}</p>)}</Part>
        )}
        {!!x.grants?.length && (
          <Part title="Government research grants" note={by}>
            {x.grants.map((g) => <p key={g.url + g.title}>{g.url ? <Out to={g.url}>{g.title}</Out> : g.title}<span className="block text-xs text-muted-foreground">{[g.agency, g.at, g.years, g.amount > 0 && usd(g.amount)].filter(Boolean).join(" · ")}</span></p>)}
          </Part>
        )}
        {!!x.trials?.length && (
          <Part title="Clinical trials they lead" note={by}>
            {x.trials.map((t) => <p key={t.url}><Out to={t.url}>{t.title}</Out><span className="block text-xs text-muted-foreground">{[t.status, t.sponsor].filter(Boolean).join(" · ")}</span></p>)}
          </Part>
        )}
        {x.papers && <Part title="Publications" note={by}><p><Out to={x.papers.url}>{plain(x.papers.n)} on PubMed</Out></p></Part>}
        {!!x.hospitals?.length && (
          <Part title="Hospitals" note="Medicare's overall rating of the hospital, not of the provider.">
            {x.hospitals.map((h) => <p key={h.url}><Out to={h.url}>{h.name}</Out>{h.stars > 0 && ` · ${h.stars} of 5 stars`}</p>)}
            <p><Out to={x.hospitals[0].own}>Their page at Medicare</Out></p>
          </Part>
        )}
        {!!x.medicare?.does.length && (
          <Part title="What they do most" note="How often in one year, for people with Medicare only.">
            {x.medicare.patients > 0 && <p>{plain(x.medicare.patients)} patients</p>}
            <Most rows={x.medicare.does} show={plain} />
          </Part>
        )}
        {!!x.medicare?.drugs.length && <Part title="What they prescribe most" note="Prescriptions in one year, for people with Medicare only."><Most rows={x.medicare.drugs} show={plain} /></Part>}
        {!!x.quality && <Part title="Medicare quality score" note="Medicare's own yearly score of their practice."><p>{Math.round(x.quality)} of 100</p></Part>}
        {x.opted_out && <Part title="Medicare"><p>Opted out: patients with Medicare pay them directly.</p></Part>}
      </div>
      <p className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>Asked on {x.day}. {x.silent.length ? `No answer from ${x.silent.join(", ")}.` : "What isn't here, the sources had nothing about."}</span>
        <Button size="sm" variant="ghost" disabled={busy} onClick={look}>{busy && <Loader2Icon className="animate-spin" />} Ask again</Button>
      </p>
    </>
  )
}

function Licenses({ p }: { p: Provider }) {
  const at = [p.license, p.address, ...(p.offices || [])].join(" ")
  const some = Object.entries(BOARDS).filter(([s]) => new RegExp(`\\b${s}\\b`).test(at))
  return (
    <p>Date of their license: {some.map(([s, [name, url]]) => <React.Fragment key={s}><Out to={url}>{name}</Out>, </React.Fragment>)}<Out to="https://www.docinfo.org/">{some.length ? "other states" : "look it up"}</Out></p>
  )
}

/** What no app may fetch: a search in the browser. */
function Elsewhere({ p }: { p: Provider }) {
  const city = /([^,]+, [A-Z]{2}) \d{5}$/.exec(p.address || "")?.[1].trim() || ""
  const google = (more: string) => `https://www.google.com/search?q=${encodeURIComponent([`"${p.name.replace(/^dr\.?\s+/i, "").split(",")[0]}"`, city, more].filter(Boolean).join(" "))}`
  return (
    <div className="grid gap-1">
      <h4 className="font-semibold">Reviews and discipline</h4>
      <p className="flex flex-wrap gap-x-4 gap-y-1">
        <Out to={google("doctor reviews")}>Google reviews</Out>
        <Out to={google("site:healthgrades.com")}>Healthgrades</Out>
        <Out to={google("site:vitals.com")}>Vitals</Out>
        <Out to="https://www.docinfo.org/">Actions by state medical boards</Out>
        <Out to="https://www.certificationmatters.org/">Board certification</Out>
      </p>
      <p className="text-xs text-muted-foreground">Review sites don&apos;t let apps fetch their reviews, so these open in your browser. Google then sees which provider you searched for.</p>
    </div>
  )
}
