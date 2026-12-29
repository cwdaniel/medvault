"use client"

// Where a doctor's name is typed: those in the health records are offered, and anything else is fine too.

import * as React from "react"
import { Autocomplete } from "@base-ui/react/autocomplete"
import { Input } from "@/components/ui/input"
import { api } from "@/lib/api"
import type { Provider } from "@/lib/records-api"
import { Face } from "./provider-pages"

const says = (p: Provider) => [p.specialty || p.profile?.specialties?.join(", "), p.places[0], p.last && `last ${p.last}`].filter(Boolean).join(" · ")

/** everybody in the records, and who a name is; null until they are here */
export function useDoctors() {
  const [all, setAll] = React.useState<Provider[] | null>(null)
  React.useEffect(() => {
    let here = true
    api<Provider[]>("/api/records/providers").then((p) => { if (here) setAll(p) }).catch(() => { if (here) setAll([]) })
    return () => { here = false }
  }, [])
  const find = (name: string) => all?.find((p) => p.name === name.trim() || p.names.includes(name.trim()))
  return { all, find }
}
export type Doctors = ReturnType<typeof useDoctors>

export function DoctorField({ id, value, onChange, doctors, placeholder = "Search your doctors, or type a name" }: {
  id: string; value: string; onChange: (name: string) => void; doctors: Doctors; placeholder?: string
}) {
  const known = doctors.find(value)
  return (
    <div className="grid gap-1">
      <Autocomplete.Root items={doctors.all || []} value={value} onValueChange={(v) => onChange(v.slice(0, 200))} itemToStringValue={(p: Provider) => p.name} openOnInputClick
        filter={(p: Provider, words: string) => {
          const text = [...p.names, p.name, p.specialty, ...(p.profile?.specialties || []), ...p.places].join(" ").toLowerCase()
          return words.toLowerCase().split(/[\s,]+/).every((w) => text.includes(w))
        }}>
        <Autocomplete.Input id={id} placeholder={placeholder} render={<Input />} />
        <Autocomplete.Portal>
          <Autocomplete.Positioner sideOffset={4} collisionPadding={8} className="isolate z-50">
            <Autocomplete.Popup className="max-h-72 w-(--anchor-width) min-w-64 overflow-auto rounded-lg border bg-popover p-1 text-sm text-popover-foreground shadow-lg outline-none data-empty:hidden">
              <Autocomplete.List>
                {(p: Provider) => (
                  <Autocomplete.Item key={p.key} value={p} className="flex cursor-default items-center gap-3 rounded-md p-2 outline-none data-highlighted:bg-accent">
                    <Face p={p} />
                    <span className="grid min-w-0"><span className="font-medium break-words">{p.name}</span><span className="text-xs text-muted-foreground">{says(p)}</span></span>
                  </Autocomplete.Item>
                )}
              </Autocomplete.List>
            </Autocomplete.Popup>
          </Autocomplete.Positioner>
        </Autocomplete.Portal>
      </Autocomplete.Root>
      {value.trim() && doctors.all && <p className="text-xs text-muted-foreground">{known ? `In your records${says(known) ? `: ${says(known)}` : ""}` : "Not in your records. That's fine, the name is kept as you type it."}</p>}
    </div>
  )
}
