"use client"

// A provider's name with a small card behind it: who they are, without leaving the page. It opens on hover, and with a
// tap or the keyboard.

import * as React from "react"
import { Popover } from "@base-ui/react/popover"
import { CircleAlertIcon, GraduationCapIcon, Loader2Icon, MailIcon, MapPinIcon, PhoneIcon } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { api } from "@/lib/api"
import type { Provider } from "@/lib/records-api"
import { cn } from "@/lib/utils"
import { Face, Out, Rating } from "./provider-pages"
import { month } from "./provider-public"

type Doctors = { all: Provider[] | null; load: () => void; goTo: (name: string) => void }
const Ctx = React.createContext<Doctors | null>(null)

/** Gets the providers once, when the first card is opened. fresh: changes when they may have changed. */
export function DoctorCards({ goTo, fresh, children }: { goTo: (name: string) => void; fresh: unknown; children: React.ReactNode }) {
  const [got, setGot] = React.useState<{ of: unknown; all: Provider[] } | null>(null)
  const asked = React.useRef<unknown>(undefined)
  const load = React.useCallback(() => {
    if (asked.current === fresh) return
    asked.current = fresh
    api<Provider[]>("/api/records/providers").then((all) => setGot({ of: fresh, all })).catch(() => { asked.current = undefined })
  }, [fresh])
  const all = got?.of === fresh ? got!.all : null
  return <Ctx.Provider value={React.useMemo(() => ({ all, load, goTo }), [all, load, goTo])}>{children}</Ctx.Provider>
}

export function Doctor({ name, className }: { name: string; className?: string }) {
  const doctors = React.useContext(Ctx)
  const [open, setOpen] = React.useState(false)
  if (!doctors) return name
  const p = doctors.all?.find((x) => x.names.includes(name))
  const go = () => { setOpen(false); doctors.goTo(p?.name || name) }
  return (
    <Popover.Root open={open} onOpenChange={(o) => { setOpen(o); if (o) doctors.load() }}>
      <Popover.Trigger openOnHover delay={250} closeDelay={200}
        render={<button type="button" className={cn("relative z-10 rounded-sm text-left underline decoration-dotted underline-offset-2 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50", className)} />}>
        {name}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner sideOffset={6} align="start" collisionPadding={8} className="isolate z-50">
          <Popover.Popup aria-label={name} className="grid w-80 max-w-[calc(100vw-1rem)] gap-2.5 rounded-lg border bg-popover p-3 text-sm text-popover-foreground shadow-lg outline-none">
            {!doctors.all ? <Loader2Icon className="m-4 animate-spin justify-self-center text-muted-foreground" />
              : !p ? <p>{name} isn&apos;t in the list of providers.</p>
                : <Who p={p} go={go} />}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  )
}

function Who({ p, go }: { p: Provider; go: () => void }) {
  const t = p.public?.training, since = p.public?.since || p.since
  const specialty = p.specialty || p.profile?.specialties?.join(", ")
  const phone = p.phone || p.profile?.phones?.[0], address = p.address || p.profile?.offices?.[0]
  const line = (Icon: typeof PhoneIcon, what: React.ReactNode) => <p className="flex gap-2"><Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" /><span className="min-w-0 break-words">{what}</span></p>
  return (
    <>
      <div className="flex gap-3">
        <Face p={p} />
        <div className="grid min-w-0 content-start gap-0.5">
          <p className="font-medium break-words">{p.name}</p>
          {specialty && <p>{specialty}</p>}
          {p.role && <Badge variant="secondary">{p.role}</Badge>}
        </div>
      </div>
      {p.public?.excluded?.since && line(CircleAlertIcon, <span className="text-flag">On the federal exclusion list since {p.public.excluded.since}</span>)}
      {p.profile?.ratings?.slice(0, 2).map((r) => <p key={r.site}><Rating r={r} /></p>)}
      {(!!t?.year || since) && line(GraduationCapIcon, [t?.year && `Graduated in ${t.year}${t.school ? `, ${t.school}` : ""}`, since && `NPI since ${month(since)}`].filter(Boolean).join(" · "))}
      {phone && line(PhoneIcon, <a href={`tel:${phone}`} className="hover:underline">{phone}</a>)}
      {p.profile?.emails?.[0] && line(MailIcon, <a href={`mailto:${p.profile.emails[0]}`} className="break-all hover:underline">{p.profile.emails[0]}</a>)}
      {address && line(MapPinIcon, <Out to={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(address)}`}>{address}</Out>)}
      <p className="text-xs text-muted-foreground">{[p.visits > 0 && `${p.visits} visit${p.visits === 1 ? "" : "s"}`, `in ${p.records} record${p.records === 1 ? "" : "s"}`, p.last && `last ${p.last}`, p.next && `next ${p.next}`].filter(Boolean).join(" · ")}</p>
      {p.source === "name" && <p className="text-xs text-muted-foreground">Details found by name. Check that it&apos;s them.</p>}
      {!specialty && !p.profile?.photo && <p className="text-muted-foreground">No details looked up yet.</p>}
      <Button size="sm" variant="outline" className="justify-self-start" onClick={go}>{specialty || p.profile?.photo ? "Everything about them" : "Look them up"}</Button>
    </>
  )
}
