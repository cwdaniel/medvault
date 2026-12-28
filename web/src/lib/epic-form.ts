// The button that fills in Epic's form for registering an app (mychart-setup.tsx). It's a bookmark: pressed on Epic's page,
// it runs there, in the browser of whoever is signed in. It finds each field by the words next to it, leaves alone what
// it isn't sure of and says so. It never saves the form and never accepts anything.

// Everything Epic hands out to a patient's app by itself (USCDI v3), by the names on its form. A live app can't be changed any more, so
// this is all of it: MedVault shows most of it, and what people build themselves can reach the rest (README: Build on it). Not the "Outside Record" ones: those are
// what an insurance company was sent.
const PAIRS = [
  "AllergyIntolerance (Patient Chart)", "Binary (Clinical Notes)", "Binary (Generated CDAs)", "Binary (Labs)", "Binary (Study)",
  "CarePlan (Encounter)", "CarePlan (Longitudinal)", "CareTeam (Longitudinal CareTeam)", "Condition (Care Plan Problem)",
  "Condition (Encounter Diagnosis)", "Condition (Health Concerns)", "Condition (Problems)", "Coverage (Patient Insurance Information)",
  "Device (Implants)", "DiagnosticReport (Results)", "DocumentReference (Clinical Notes)", "DocumentReference (Generated CDAs)",
  "DocumentReference (Labs)", "Encounter (Patient Chart)", "Goal (Care Plan Goal)", "Goal (Patient)", "Immunization (Patient Chart)",
  "Location (Organizational Directory)", "Media (Study)", "Medication (Organization Med List)", "MedicationDispense (Fill Status)",
  "MedicationRequest (Signed Medication Order)", "Observation (Assessments)", "Observation (Labs)", "Observation (SDOH Assessments)",
  "Observation (SmartData Elements)", "Observation (Social History)", "Observation (Study Finding)", "Observation (Vital Signs)",
  "Organization (Organizational Directory)", "Patient (Demographics)", "Practitioner (Organizational Directory)",
  "PractitionerRole (Organizational Directory)", "Procedure (Orders)", "Procedure (SDOH Intervention)", "Procedure (Surgeries)",
  "RelatedPerson (Friends and Family)", "RelatedPerson (Proxy)", "ServiceRequest (Community Resource ServiceRequest)",
  "ServiceRequest (Orders)", "Specimen (Patient Chart)"]
/** what Epic calls the things MedVault reads */
export const APIS = [...PAIRS.flatMap((p) => ["Read", "Search"].map((what) => `${p.replace(" ", `.${what} `)} (R4)`)), "Provenance.Read (R4)"]

export const SUMMARY = "Keeps a complete copy of your own health records on your own computer."
export const DESCRIPTION = "MedVault is a self-hosted health record for one household. It keeps a complete copy of what MyChart shares about you: visits, "
  + "notes, results, medicines, allergies, conditions, vaccines, procedures, providers, insurance, care plans, devices and the rest. It stores this on "
  + "the household's own server, shows it to you, and lets you use it in your own tools. It changes nothing in MyChart."
/** what every MedVault does with the data; the same page for all of them */
export const TERMS = "https://github.com/cwdaniel/medvault/blob/main/TERMS.md"

/** Runs on Epic's page, so it may only use what is passed in. */
async function fill(app: { name: string; back: string; apis: string[]; summary: string; description: string; terms: string }) {
  if (!/(^|\.)epic\.com$/.test(location.hostname)) { alert("Open Epic's page for your app first, then press this button there."); return }
  const did: string[] = [], left: string[] = []
  const words = (e: Element) => ((e as HTMLElement).innerText || "").replace(/\s+/g, " ").trim()
  const shown = (e: Element) => e.getClientRects().length > 0
  const pause = (ms: number) => new Promise((r) => setTimeout(r, ms))
  const told = (e: Element) => { for (const what of ["input", "change", "blur"]) e.dispatchEvent(new Event(what, { bubbles: true })) }

  // the one field that goes with these words: its label's, or the only one in the smallest box around them
  const beside = (question: RegExp, kind: string) => {
    const texts = [...document.querySelectorAll("label,legend,span,td,th,p,b,strong,h3,h4,h5,div")]
      .filter((e) => shown(e) && words(e).length < 120 && question.test(words(e))).sort((a, b) => words(a).length - words(b).length)
    for (const t of texts) {
      const own = t instanceof HTMLLabelElement ? t.control : null
      if (own?.matches(kind) && shown(own)) return own as HTMLElement
      for (let box: Element | null = t, up = 0; box && up < 4; box = box.parentElement, up++) {
        const fields = [...box.querySelectorAll(kind)].filter(shown)
        if (fields.length === 1) return fields[0] as HTMLElement
        if (fields.length) break
      }
    }
    return null
  }
  const type = (what: string, question: RegExp, text: string) => {
    const f = beside(question, "input[type=text],input[type=url],input:not([type]),textarea") as HTMLInputElement | null
    if (!f) { left.push(what); return }
    if (f.value.trim() && f.value.trim() !== text) { left.push(`${what} (there is something in it already)`); return }
    f.focus(); f.value = text; told(f)
    did.push(what)
  }
  const tick = (what: string, question: RegExp, on = true) => {
    const f = beside(question, "input[type=checkbox],input[type=radio]") as HTMLInputElement | null
    if (!f) return false
    if (f.checked !== on) f.click()
    if (f.checked === on) did.push(what)
    return f.checked === on
  }
  const choose = (what: string, question: RegExp, answer: RegExp) => {
    for (const s of [...document.querySelectorAll("select")].filter(shown)) {
      const o = [...s.options].filter((x) => answer.test(x.text.trim()))
      if (o.length !== 1 || beside(question, "select") !== s) continue
      s.value = o[0].value; told(s)
      did.push(what)
      return
    }
    if (!tick(what, answer)) left.push(what)
  }

  type("Name", /^(application|app) name\b/i, app.name)
  choose("Audience: Patients", /audience|consumer type/i, /^patients?$/i)
  await pause(800)          // what comes next on the form depends on that
  choose("Automatic distribution: USCDI v3", /automatic client distribution|auto.?download/i, /^uscdi v3$/i)
  await pause(800)

  // the list of what the app may read
  const plain = (s: string) => s.trim().toLowerCase()
  const lines = (id: string) => [...(document.getElementById(id)?.getElementsByTagName("li") ?? [])]
  for (let i = 0; i < 20 && !lines("availableWebServices").length; i++) await pause(500)
  const chosen = () => new Set(lines("selectedWebServices").map((x) => plain(words(x))))
  let first = true
  for (const x of lines("availableWebServices").filter((x) => app.apis.some((a) => plain(a) === plain(words(x))) && !chosen().has(plain(words(x))))) {
    x.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: !first, metaKey: !first }))
    first = false
  }
  await pause(800)
  const add = (window as unknown as Record<string, unknown>)["Epic$USCDI$App$AddServices"]
  if (!first && typeof add === "function") { add(0); await pause(1500) }
  const missing = app.apis.filter((a) => !chosen().has(plain(a))), extra = chosen().size - (app.apis.length - missing.length)
  if (missing.length === app.apis.length) left.push("the list of APIs")
  else did.push(`${app.apis.length - missing.length} of ${app.apis.length} APIs`)
  if (missing.length && missing.length < app.apis.length) left.push(`these APIs: ${missing.join(", ")}`)
  if (extra > 0) left.push(`take out ${extra} API${extra === 1 ? "" : "s"} MedVault doesn't use`)

  type("Return address", /^(endpoint|redirect) ur[il]s?\b/i, app.back)
  if (!tick("Can register dynamic clients", /can register dynamic clients/i)) left.push("Can Register Dynamic Clients")
  if (!tick("Not a confidential client", /confidential client/i, false)) left.push("Confidential client: leave it off")
  // only there once the form has been saved
  const later = left.length
  choose("SMART on FHIR version: R4", /smart on fhir version/i, /^r4$/i)
  choose("SMART scope version: v2", /smart scope version/i, /^smart v2$/i)
  choose("FHIR IDs: 64 characters", /fhir id generation/i, /64.character/i)
  type("Terms and Conditions URL", /^terms (and|&) conditions\b.*\bur[il]\b/i, app.terms)
  type("Summary", /^summary\b/i, app.summary)
  type("Description", /^description\b/i, app.description)
  const notYet = left.splice(later)

  alert([did.length ? `Filled in:\n- ${did.join("\n- ")}` : "Nothing could be filled in. Is this the page for a new app?",
    left.length ? `Please do these yourself, as MedVault lists them:\n- ${left.join("\n- ")}` : "",
    notYet.length ? `Not found yet (some only appear after you save; press this button again then):\n- ${notYet.join("\n- ")}` : "",
    "Check everything, then save it yourself."].filter(Boolean).join("\n\n"))
}

/** the bookmark's address */
export const fillButton = (name: string, back: string) =>
  `javascript:${encodeURIComponent(`(${fill.toString()})(${JSON.stringify({ name, back, apis: APIS, summary: SUMMARY, description: DESCRIPTION, terms: TERMS })})`)}`
