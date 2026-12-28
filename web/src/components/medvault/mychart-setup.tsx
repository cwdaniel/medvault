"use client"

// Registering this MedVault with Epic, step by step: once for each server, by whoever runs it.

import * as React from "react"
import { CheckIcon, CircleAlertIcon, CopyIcon, ExternalLinkIcon, GripVerticalIcon, Loader2Icon } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { api, post } from "@/lib/api"
import { APIS, DESCRIPTION, fillButton, SUMMARY, TERMS } from "@/lib/epic-form"
import { cn } from "@/lib/utils"
import { usePeople } from "./people"

type Known = "yes" | "no" | "address" | "unsure" | null
type Setup = {
  /** fixed: it's in the settings file, so it can't be changed here */
  sandbox: { id: string; fixed: boolean; known: Known }
  production: { id: string; fixed: boolean; known: Known; asked?: number; yes?: number }
}
const STEPS = ["Account", "Form", "Test", "Go live"]
const failed = (e: unknown) => { toast.error((e as Error).message) }

export function Copy({ text, label }: { text: string; label?: string }) {
  const [copied, setCopied] = React.useState(false)
  return (
    <div className="flex min-w-0 items-center gap-2 text-sm">
      {label && <span className="w-28 shrink-0 text-muted-foreground">{label}</span>}
      <code className="min-w-0 flex-1 rounded-md bg-muted px-2 py-1.5 text-xs break-words">{text}</code>
      <Button type="button" size="icon-sm" variant="outline" aria-label={`Copy ${label || ""}`} title="Copy"
        // browsers only let a page copy on this PC or over https
        onClick={() => !navigator.clipboard ? void toast.info("Select the text and copy it. This browser doesn't let MedVault do it.") : void navigator.clipboard.writeText(text).then(() => setCopied(true)).catch(failed)}>{copied ? <CheckIcon /> : <CopyIcon />}</Button>
    </div>
  )
}

const Out = ({ to, children }: { to: string; children: React.ReactNode }) => (
  <Button nativeButton={false} variant="outline" className="justify-self-start" render={<a href={to} target="_blank" rel="noopener noreferrer" />}><ExternalLinkIcon /> {children}</Button>
)

export function MyChartSetup({ returnUrl, connect }: { returnUrl: string; connect: () => void }) {
  const { reload, pick } = usePeople()
  const [setup, setSetup] = React.useState<Setup | null>(null)
  const [step, setStep] = React.useState<number | null>(null)
  const [error, setError] = React.useState("")
  const [name, setName] = React.useState("MedVault at home")
  const [busy, setBusy] = React.useState(false)
  const load = React.useCallback(() => api<Setup>("/api/mychart/setup").then((s) => { setSetup(s); setError("") }).catch((e) => setError((e as Error).message)), [])
  React.useEffect(() => { void load() }, [load])

  const at = step ?? (setup?.production.id ? 3 : setup?.sandbox.id ? 2 : 0)
  const waiting = !!setup && ((at === 2 && !!setup.sandbox.id && setup.sandbox.known !== "yes") || (at === 3 && !!setup.production.id && setup.production.known !== "yes"))
  React.useEffect(() => {
    if (!waiting) return
    const t = setInterval(load, 60_000)
    return () => clearInterval(t)
  }, [waiting, load])

  const save = async (which: "sandbox" | "production", id: string) => {
    setBusy(true)
    try { await post("/api/mychart/setup", { [which]: id }, "PUT"); await load() } catch (e) { failed(e) }
    setBusy(false)
  }
  // Epic's patient is made up, so they get a person of their own here
  const tryIt = async () => {
    setBusy(true)
    try {
      const { id } = await post<{ id: number }>("/api/profiles", { name: "Epic's test patient", dob: "" })
      await reload()
      pick(id)
      location.hash = "mychart?try=sandbox"
    } catch (e) { failed(e); setBusy(false) }
  }

  return (
    <DialogContent className="max-h-[90vh] overflow-auto sm:max-w-2xl">
      <DialogHeader>
        <DialogTitle>Set up MyChart</DialogTitle>
        <DialogDescription>
          Hospitals only talk to apps that Epic, the company behind MyChart, knows. You register your MedVault there once, for free, and then
          everybody here can connect their own MyChart. It isn&apos;t instant: after the last step, each hospital takes up to two days to learn
          your MedVault&apos;s ID. MedVault watches yours and tells you when it&apos;s ready.
        </DialogDescription>
      </DialogHeader>
      <ol className="flex flex-wrap gap-1.5">
        {STEPS.map((s, i) => (
          <li key={s}><button type="button" onClick={() => setStep(i)} aria-current={i === at ? "step" : undefined}
            className={cn("rounded-md px-2.5 py-1 text-sm text-muted-foreground hover:bg-muted", i === at && "bg-muted font-medium text-foreground")}>{i + 1}. {s}</button></li>
        ))}
      </ol>
      {!setup ? (error ? <p className="text-sm text-destructive">{error}</p> : <Loader2Icon className="m-6 animate-spin justify-self-center text-muted-foreground" />) : (
        <div className="grid min-w-0 gap-4 text-sm leading-relaxed">
          {at === 0 && (
            <>
              <p>Make an account on Epic&apos;s site for developers. You don&apos;t have to be one. MedVault can&apos;t do this part for you: Epic wants to know who you are, and its terms are yours to accept.</p>
              <Out to="https://fhir.epic.com/Developer/Index">Open Epic&apos;s site</Out>
              <ul className="grid list-disc gap-1.5 pl-5">
                <li>The form asks for a company. If you don&apos;t have one, give your own name.</li>
                <li>With a personal email address, Epic says it recommends a business one. That&apos;s only advice: press Submit again and it goes through.</li>
                <li>Epic then sends you an email. Follow the link in it to confirm your address.</li>
              </ul>
              <p className="text-muted-foreground">
                By its privacy policy, Epic may give your contact details to hospitals and regulators. A public listing is something you&apos;d have to
                ask and pay for. None of your health records are part of this.
              </p>
              <p>Come back when you&apos;re signed in there.</p>
            </>
          )}
          {at === 1 && (
            <>
              <div className="grid gap-1.5">
                <Label htmlFor="mv-epic-name">What should your family see when they connect?</Label>
                <Input id="mv-epic-name" value={name} maxLength={60} onChange={(e) => setName(e.target.value)} />
              </div>
              <ol className="grid list-decimal gap-3 pl-5">
                <li>
                  Drag this button to your browser&apos;s bookmarks bar (Ctrl+Shift+B shows the bar):
                  <FillButton name={name.trim() || "MedVault"} back={returnUrl} />
                </li>
                <li><div className="grid gap-2">On Epic&apos;s site, open Build Apps and create a new app.<Out to="https://fhir.epic.com/Developer/Apps">Open Build Apps</Out></div></li>
                <li>On the form, press the button in your bookmarks bar. It fills in what it can and tells you what is left.</li>
                <li>Look for the line that says the app will be <b>automatically downloaded</b> to customers. If it isn&apos;t there, an API is on the list that
                  shouldn&apos;t be.</li>
                <li>Check it against the list below and save it. More fields appear: press the button once more.</li>
                <li>Press <b>Save &amp; Ready for Sandbox</b>. Epic then shows two client IDs.</li>
              </ol>
              <p className="rounded-lg bg-muted p-3">
                <b>Registered already, and MedVault should read more?</b> A live app can&apos;t be changed, so make a second one the same way. Drag the button above to
                the bookmarks bar again first: the one there has the old list. Paste the new IDs over the old ones in the next steps, and leave the old app at Epic
                as it is. Once a hospital knows the new ID, connect it again.
              </p>
              <details className="rounded-lg border p-3">
                <summary className="cursor-pointer font-medium">What has to be on the form</summary>
                <div className="mt-3 grid gap-2">
                  <Copy label="Name" text={name.trim() || "MedVault"} />
                  <p>Application audience: <b>Patients</b>. Automatic client distribution: <b>USCDI v3</b>.</p>
                  <Copy label="Endpoint URI" text={returnUrl} />
                  <p>Can register dynamic clients: <b>on</b>, with <b>JWT Bearer</b>. Confidential client: <b>off</b>.</p>
                  <p>After saving: SMART on FHIR version <b>R4</b>, SMART scope version <b>v2</b>, FHIR IDs <b>64-character-limited</b>.</p>
                  <Copy label="Terms URL" text={TERMS} />
                  <Copy label="Summary" text={SUMMARY} />
                  <Copy label="Description" text={DESCRIPTION} />
                  <p>These APIs and no others:</p>
                  <ul className="grid gap-x-4 text-xs text-muted-foreground sm:grid-cols-2">{APIS.map((a) => <li key={a}>{a}</li>)}</ul>
                </div>
              </details>
            </>
          )}
          {at === 2 && (
            <>
              <EpicId key={setup.sandbox.id} label="Non-production client ID" now={setup.sandbox} busy={busy} save={(id) => save("sandbox", id)} />
              <Says known={setup.sandbox.known} returnUrl={returnUrl} yes="Epic's test hospital knows your MedVault."
                no="Epic's test hospital doesn't know this ID yet. That can take a few hours. This page looks again every minute, and you can close it." />
              {setup.sandbox.known === "yes" && (
                <div className="grid gap-2 rounded-lg border p-3">
                  <p>Try it with Epic&apos;s made-up patient. MedVault adds a person called &quot;Epic&apos;s test patient&quot; for this, whom you can delete afterwards. Sign in with:</p>
                  <Copy label="User name" text="fhirjason" />
                  <Copy label="Password" text="epicepic1" />
                  <Button className="justify-self-start" disabled={busy} onClick={tryIt}>{busy && <Loader2Icon className="animate-spin" />} Try it</Button>
                </div>
              )}
            </>
          )}
          {at === 3 && (
            <>
              <p>On your app&apos;s page at Epic, answer the questions about how data is used, and mark the app <b>Ready for Production</b>. From then on only the endpoint URI can be changed.</p>
              <Out to="https://fhir.epic.com/Developer/Apps">Open Build Apps</Out>
              <p className="text-muted-foreground">
                The answers are yours to give, and everybody who connects sees them. For a MedVault at home: the records stay on your own server, nobody
                sells or shares them, and what you delete in MedVault is gone from it.
              </p>
              <EpicId key={setup.production.id} label="Production client ID" now={setup.production} busy={busy} save={(id) => save("production", id)} />
              <Says known={setup.production.known} returnUrl={returnUrl}
                yes={`${setup.production.yes} of the ${setup.production.asked} hospitals MedVault just asked know it.${setup.production.yes === setup.production.asked ? "" : " The others follow within a day or two."} Choose yours now, and MedVault tells you when each one is ready.`}
                no={`The hospitals don't know this ID yet. They only hear of it once the app is marked Ready for Production at Epic; from then on it can take up to two days. If it takes longer, check that the endpoint URI at Epic is exactly ${returnUrl}`} />
            </>
          )}
        </div>
      )}
      {setup && (
        <DialogFooter>
          {at > 0 && <Button variant="outline" className="sm:mr-auto" onClick={() => setStep(at - 1)}>Back</Button>}
          {at < 3 ? <Button variant={at === 2 && !setup.sandbox.id ? "outline" : "default"} onClick={() => setStep(at + 1)}>Next</Button>
            : <Button disabled={!setup.production.id} onClick={connect}>Choose your hospitals</Button>}
        </DialogFooter>
      )}
    </DialogContent>
  )
}

/** A link to drag, not to press. React won't write an address like this one itself, for good reasons that don't apply here. */
function FillButton({ name, back }: { name: string; back: string }) {
  const link = React.useRef<HTMLAnchorElement>(null)
  React.useEffect(() => { link.current?.setAttribute("href", fillButton(name, back)) }, [name, back])
  return (
    <a ref={link} draggable onClick={(e) => { e.preventDefault(); toast.info("Drag it to the bookmarks bar, then press it on Epic's page.") }}
      className="mt-1.5 flex w-fit cursor-grab items-center gap-1.5 rounded-lg border border-info bg-info/10 px-3 py-1.5 font-medium"><GripVerticalIcon className="size-4" />Fill in for MedVault</a>
  )
}

function EpicId({ label, now, busy, save }: { label: string; now: { id: string; fixed: boolean }; busy: boolean; save: (id: string) => void }) {
  const [id, setId] = React.useState(now.id)
  const field = `mv-epic-${label.slice(0, 3)}`
  return (
    <form className="grid gap-1.5" onSubmit={(e) => { e.preventDefault(); save(id) }}>
      <Label htmlFor={field}>{label}</Label>
      <div className="flex gap-2">
        <Input id={field} value={id} disabled={now.fixed} onChange={(e) => setId(e.target.value)} autoComplete="off" placeholder="Copy it from your app's page at Epic" />
        <Button type="submit" disabled={busy || now.fixed || id.trim() === now.id}>Save</Button>
      </div>
      <p className="text-xs text-muted-foreground">{now.fixed ? "Set in MedVault's settings file." : "It's for your MedVault only. Epic asks you not to pass it on."}</p>
    </form>
  )
}

function Says({ known, yes, no, returnUrl }: { known: Known; yes: string; no: string; returnUrl: string }) {
  if (!known) return null
  if (known === "address") {
    return (
      <div className="grid gap-2 rounded-lg bg-flag/10 p-3">
        <p className="flex gap-2"><CircleAlertIcon className="mt-0.5 size-4 shrink-0 text-flag" />Epic knows this ID, but with another endpoint URI. Change it on your app&apos;s page to exactly this:</p>
        <Copy text={returnUrl} />
      </div>
    )
  }
  return (
    <p className="flex gap-2 rounded-lg bg-muted p-3">
      {known === "yes" ? <CheckIcon className="mt-0.5 size-4 shrink-0 text-info" /> : <Loader2Icon className="mt-0.5 size-4 shrink-0 animate-spin text-muted-foreground" />}
      {known === "yes" ? yes : known === "no" ? no : "Epic's server isn't giving a clear answer right now. This page asks again every minute."}
    </p>
  )
}
