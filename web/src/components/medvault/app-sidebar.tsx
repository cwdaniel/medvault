"use client"

// Left navigation, adapted from shadcn's dashboard-01 block (inset sidebar).

import * as React from "react"
import { ClipboardListIcon, Columns2Icon, FileTextIcon, FolderHeartIcon, FolderOpenIcon, HeartPulseIcon, MessageCircleQuestionMarkIcon, MessageSquareTextIcon, PersonStandingIcon, ScanLineIcon, LoaderIcon, CircleAlertIcon, CheckIcon, WaypointsIcon } from "lucide-react"
import {
  Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupContent, SidebarGroupLabel,
  SidebarHeader, SidebarMenu, SidebarMenuBadge, SidebarMenuButton, SidebarMenuItem, SidebarRail, useSidebar,
} from "@/components/ui/sidebar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { fmtDate } from "@/lib/api"
import { cn } from "@/lib/utils"
import { useReadyHospitals } from "./mychart-news"
import { useRecordNews } from "./records-news"
import { Account, PersonSwitcher } from "./people"
import { useMV } from "./store"

export function AppSidebar(props: React.ComponentProps<typeof Sidebar>) {
  const { studies, study, view, openStudy, openChat, openCompare, openReport, openQuestions, openVisits, openRecords, openBody, setDialog, jobs } = useMV()
  // on a phone the sidebar is a sheet over the page: close it once something is picked, or the
  // study / view that just opened stays hidden behind it
  const { isMobile, setOpenMobile } = useSidebar()
  const ready = useReadyHospitals(), noticed = useRecordNews()
  const go = (f: () => unknown) => () => { f(); if (isMobile) setOpenMobile(false) }
  return (
    <Sidebar collapsible="offcanvas" {...props}>
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton className="data-[slot=sidebar-menu-button]:p-1.5!" render={<div />}>
              <ScanLineIcon className="size-5! text-info" />
              <span className="text-base font-semibold">Med<span className="text-info">Vault</span></span>
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem><PersonSwitcher /></SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupContent>
            <SidebarMenu>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "chat"} onClick={go(openChat)} tooltip="Ask the medical AI anything — no image needed">
                  <MessageSquareTextIcon /> <span>Ask the AI</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "records" && !view.tab} onClick={go(() => openRecords())}
                  tooltip="Visits, lab results, tests and documents from every doctor">
                  <FolderHeartIcon /> <span>Health records</span>
                </SidebarMenuButton>
                {ready + noticed > 0 && <SidebarMenuBadge className={noticed ? "bg-info/15 text-info" : "bg-ok/15 text-ok"}
                  title={[noticed && `Changes in new results: ${noticed}`, ready && `Hospitals you can connect now: ${ready}`].filter(Boolean).join(". ")}>{ready + noticed}</SidebarMenuBadge>}
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "records" && view.tab === "journey"} onClick={go(() => openRecords("journey"))}
                  tooltip="What led to what, how each doctor sees it, and what is still open">
                  <WaypointsIcon /> <span>Journey</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "body"} onClick={go(openBody)}
                  tooltip="Mark on a body where it hurts, for the doctor">
                  <PersonStandingIcon /> <span>Where it hurts</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "visits"} onClick={go(() => openVisits())}
                  tooltip="Say what's going on; the AI turns it into a page for the doctor">
                  <ClipboardListIcon /> <span>Prepare for a visit</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "compare"} onClick={go(() => openCompare())}
                  tooltip="Line up scans of the same type from different dates">
                  <Columns2Icon /> <span>Compare over time</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "report"} onClick={go(() => openReport())}
                  tooltip="Comparison slices collected for your doctor">
                  <FileTextIcon /> <span>Reports</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton isActive={view.kind === "questions"} onClick={go(openQuestions)}
                  tooltip="Every spot you tagged, with your questions for the doctor">
                  <MessageCircleQuestionMarkIcon /> <span>Questions</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton onClick={go(() => setDialog("profile"))}>
                  <HeartPulseIcon /> <span>Health info</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
              <SidebarMenuItem>
                <SidebarMenuButton onClick={go(() => setDialog("import"))}>
                  <FolderOpenIcon /> <span>Import a folder of scans</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        <SidebarGroup>
          <SidebarGroupLabel>Studies</SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu>
              {studies.map((s) => (
                <SidebarMenuItem key={s.study_uid}>
                  <SidebarMenuButton
                    size="lg"
                    className="h-auto py-2"
                    isActive={view.kind === "study" && study?.study_uid === s.study_uid}
                    onClick={go(() => openStudy(s.study_uid))}
                  >
                    <div className="flex min-w-0 flex-col gap-1">
                      <span className="truncate font-medium">{s.description || "Untitled study"}</span>
                      <span className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
                        {fmtDate(s.study_date)}
                        {(s.modalities || "").split(",").filter(Boolean).map((m) => (
                          <Badge key={m} variant="secondary" className="h-4 px-1.5 text-[10px]">{m}</Badge>
                        ))}
                        {s.flags ? (
                          <Badge className="h-4 bg-flag/15 px-1.5 text-[10px] text-flag">{s.flags} flagged</Badge>
                        ) : s.analyzed ? (
                          <Badge className="h-4 bg-ok/15 px-1.5 text-[10px] text-ok">reviewed</Badge>
                        ) : null}
                      </span>
                    </div>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
              {!studies.length && <div className="px-2 text-sm text-muted-foreground">No studies yet — use Import to point at a folder of scans.</div>}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>

      <SidebarFooter>
        <div className="px-2 text-xs font-medium text-muted-foreground">Activity</div>
        <div className="flex max-h-24 flex-col md:max-h-56 gap-2 overflow-auto px-2 pb-1">
          {jobs.slice(0, 6).map((j) => (
            <div key={j.id} className="text-xs">
              <div className="flex items-center gap-1.5">
                {j.status === "running" || j.status === "queued" ? <LoaderIcon className="size-3 animate-spin text-info" />
                  : j.status === "error" ? <CircleAlertIcon className="size-3 text-destructive" />
                  : j.status === "asking" ? <CircleAlertIcon className="size-3 text-flag" />
                  : <CheckIcon className="size-3 text-ok" />}
                <span className="truncate font-medium">{j.kind === "import" ? "Import" : j.kind === "compare" ? "Compare" : j.kind === "records" ? "Document" : "AI"}: {j.target}</span>
              </div>
              <div className={cn("mt-0.5 line-clamp-2 break-words text-muted-foreground", j.status === "error" && "text-destructive")} title={j.message}>
                {j.message}
              </div>
              {j.status === "asking" && <Button size="sm" variant="outline" className="mt-1 h-7" onClick={go(() => setDialog("whose"))}>Say whose scans these are</Button>}
              {(j.status === "running" || j.status === "queued") && (
                <div className="mt-1 h-1 overflow-hidden rounded bg-muted">
                  <div className="h-full bg-info transition-all" style={{ width: `${Math.round(j.progress * 100)}%` }} />
                </div>
              )}
            </div>
          ))}
          {!jobs.length && <div className="text-xs text-muted-foreground">Nothing yet</div>}
        </div>
        <Account />
      </SidebarFooter>
      <SidebarRail />
    </Sidebar>
  )
}
