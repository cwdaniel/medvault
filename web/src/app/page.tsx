"use client"

// MedVault dashboard. Shell from shadcn's dashboard-01 block: inset sidebar + site header.

import * as React from "react"
import { api } from "@/lib/api"
import { DISCLAIMER, reportPdfUrl, type Report } from "@/lib/compare-api"
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar"
import { AppSidebar } from "@/components/medvault/app-sidebar"
import { SiteHeader } from "@/components/medvault/site-header"
import { StudyView } from "@/components/medvault/study-view"
import { ChatView } from "@/components/medvault/chat-view"
import { CompareView } from "@/components/medvault/compare-view"
import { DetailsDialog, ImportDialog, ProfileDialog } from "@/components/medvault/dialogs"
import { MVProvider, useMV } from "@/components/medvault/store"

function Main() {
  const { view } = useMV()
  if (view.kind === "study") return <StudyView />
  if (view.kind === "chat") return <ChatView />
  if (view.kind === "compare") return <CompareView />
  if (view.kind === "report") return <ReportsPlaceholder />
  return (
    <div className="m-auto max-w-md p-6 text-center leading-relaxed text-muted-foreground">
      <h2 className="mb-2 text-xl font-semibold text-foreground">Insert an imaging CD</h2>
      <p>MedVault copies the images automatically, then MedGemma and TotalSegmentator start reading them.
        You can also import a folder you&apos;ve already copied.</p>
    </div>
  )
}

// Stand-in until the Report view (report-view.tsx) lands: lists reports with their PDF.
function ReportsPlaceholder() {
  const [reports, setReports] = React.useState<Report[] | null>(null)
  React.useEffect(() => { api<Report[]>("/api/reports").then(setReports).catch(() => setReports([])) }, [])
  return (
    <div className="m-auto grid max-w-md gap-2 p-6 text-sm">
      <h2 className="text-xl font-semibold">Reports</h2>
      {reports === null ? <p className="text-muted-foreground">Loading…</p>
        : !reports.length ? <p className="text-muted-foreground">No reports yet — use <b>Add to report</b> in Compare over time.</p>
        : reports.map((r) => (
          <a key={r.id} href={reportPdfUrl(r.id)} className="rounded-lg border px-3 py-2 hover:bg-muted">{r.title} <span className="text-muted-foreground">· PDF</span></a>
        ))}
      <p className="mt-2 text-xs text-muted-foreground">{DISCLAIMER}</p>
    </div>
  )
}

export default function Page() {
  return (
    <MVProvider>
      <SidebarProvider
        className="h-full"
        style={{ "--sidebar-width": "calc(var(--spacing) * 72)", "--header-height": "calc(var(--spacing) * 12)" } as React.CSSProperties}
      >
        <AppSidebar variant="inset" />
        <SidebarInset className="min-h-0 overflow-hidden">
          <SiteHeader />
          <div className="flex min-h-0 flex-1 flex-col">
            <Main />
          </div>
        </SidebarInset>
      </SidebarProvider>
      <ProfileDialog />
      <DetailsDialog />
      <ImportDialog />
    </MVProvider>
  )
}
