"use client"

// Tells the open person when a hospital they are waiting for has learned MedVault's ID, wherever in the app they are.

import * as React from "react"
import { toast } from "sonner"
import { api } from "@/lib/api"
import type { Link } from "./mychart"
import { useMV } from "./store"

const TOLD = "mv-mychart-told"       // the notices already shown in this browser
const told = (): number[] => { try { return JSON.parse(localStorage.getItem(TOLD) || "[]") } catch { return [] } }

/** how many hospitals can be connected now */
export function useReadyHospitals() {
  const { openRecords } = useMV()
  const [ready, setReady] = React.useState(0)
  const open = React.useRef(openRecords)
  React.useEffect(() => { open.current = openRecords })
  React.useEffect(() => {
    let here = true
    const shown: string[] = []
    const take = (links: Link[]) => {
      if (!here) return
      const now = links.filter((l) => l.status === "ready")
      setReady(now.length)
      for (const l of now.filter((x) => !told().includes(x.id))) {
        localStorage.setItem(TOLD, JSON.stringify([...told(), l.id].slice(-100)))
        const id = `mychart-${l.id}`
        shown.push(id)
        toast.success(`${l.hospital} is ready`, {
          id, duration: Infinity, closeButton: true, description: "It knows your MedVault now. Sign in to MyChart to connect it.",
          action: { label: "Show", onClick: () => open.current() },
        })
      }
    }
    // asked by the page itself, which doesn't count as somebody using MedVault
    const look = () => api<{ links: Link[] }>("/api/mychart", { headers: { "X-Background": "1" } }).then((s) => take(s.links)).catch(() => {})
    const heard = (e: Event) => take((e as CustomEvent<Link[]>).detail)
    void look()
    const t = setInterval(look, 60_000)
    window.addEventListener("mychart", heard)
    return () => { here = false; clearInterval(t); window.removeEventListener("mychart", heard); shown.forEach((id) => toast.dismiss(id)) }
  }, [])
  return ready
}
