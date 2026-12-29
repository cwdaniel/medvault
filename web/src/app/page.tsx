"use client"

// MedVault dashboard. Shell from shadcn's dashboard-01 block: inset sidebar + site header.

import * as React from "react"
import dynamic from "next/dynamic"
import { Button } from "@/components/ui/button"
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar"
import { AppSidebar } from "@/components/medvault/app-sidebar"
import { SiteHeader } from "@/components/medvault/site-header"
import { StudyView } from "@/components/medvault/study-view"
import { ChatView } from "@/components/medvault/chat-view"
import { ReportView } from "@/components/medvault/report-view"
import { CompareView } from "@/components/medvault/compare-view"
import { QuestionsView } from "@/components/medvault/questions-view"
import { VisitView } from "@/components/medvault/visit-view"
import { RecordsView } from "@/components/medvault/records-view"
import { AppointmentView } from "@/components/medvault/appointment-view"
import { DetailsDialog, ImportDialog, ProfileDialog, WhoseScansDialog } from "@/components/medvault/dialogs"
import { PeopleProvider } from "@/components/medvault/people"
import { MVProvider, useMV } from "@/components/medvault/store"

// three.js + NiiVue's NIfTI loader only load in the browser, and only once someone opens Fly
const FlyView = dynamic(() => import("@/components/medvault/fly-view").then((m) => m.FlyView), {
  ssr: false,
  loading: () => <div className="flex h-full items-center justify-center text-sm text-muted-foreground">Loading the fly-through view…</div>,
})

const BodyView = dynamic(() => import("@/components/medvault/body-view").then((m) => m.BodyView), {
  ssr: false,
  loading: () => <div className="flex h-full items-center justify-center text-sm text-muted-foreground">Loading the body…</div>,
})

function Main() {
  const { view, setDialog } = useMV()
  if (view.kind === "study") return <StudyView />
  if (view.kind === "chat") return <ChatView />
  if (view.kind === "compare") return <CompareView />
  if (view.kind === "report") return <ReportView />
  if (view.kind === "questions") return <QuestionsView />
  if (view.kind === "visits") return <VisitView />
  if (view.kind === "records") return <RecordsView key={view.tab || ""} start={view.tab} />
  if (view.kind === "body") return <BodyView />
  if (view.kind === "fly") return <FlyView key={view.seriesUid} seriesUid={view.seriesUid} />
  if (view.kind === "appointment") return <AppointmentView key={view.reportId} reportId={view.reportId} />
  return (
    <div className="m-auto max-w-md p-6 text-center leading-relaxed text-muted-foreground">
      <h2 className="mb-2 text-xl font-semibold text-foreground">Import a folder of scans</h2>
      <p>Point MedVault at the folder that holds the images (a copied CD, a USB stick, a download).
        It copies them in, then MedGemma and TotalSegmentator start reading them.</p>
      <Button className="mt-4" onClick={() => setDialog("import")}>Choose a folder…</Button>
    </div>
  )
}

export default function Page() {
  return (
    <PeopleProvider>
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
      <WhoseScansDialog />
    </MVProvider>
    </PeopleProvider>
  )
}
