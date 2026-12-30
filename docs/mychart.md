# Connect MyChart

MedVault can get visits, notes, results, medicines, allergies, conditions, vaccines, procedures, your providers and everything
else MyChart shares straight from any hospital that uses it, and look for new ones every day. Everybody connects their own MyChart, or that of
a child or parent they have access to. The password is typed on the hospital's own page; MedVault never sees it.

## Register your MedVault

Hospitals only talk to apps that Epic, the company behind MyChart, knows. So whoever runs this server
registers their MedVault there once, for free. Press **Connect MyChart** and MedVault guides you through it:

1. **Account:** you make an account on Epic's site for developers and accept its terms. MedVault can't do that for you. Epic
   recommends a business email address, but takes a personal one: press Submit again. By
   [its privacy policy](https://open.epic.com/Home/PrivacyPolicy), Epic may give your contact details to hospitals and regulators.
2. **Form:** MedVault gives you a button for your bookmarks bar that fills in Epic's form. You check the form and save it.
3. **Test:** you paste the ID Epic gives you. MedVault watches until Epic's test hospital knows it (a few hours at most), and lets
   you try everything with a made-up patient.
4. **Go live:** you answer Epic's questions about how data is used, mark the app ready for production, and paste the second ID.
   After that, everybody here connects by themselves.

**It isn't instant.** After the last step, each hospital takes up to two days to learn your MedVault's ID. Pick the ones you use right
away: MedVault checks them every half hour and tells you in the app when each one is ready to connect.

**To let MedVault read more later,** register a second app the same way, because one that is live can't be changed. Drag the button to
your bookmarks bar again first, and paste the new IDs over the old ones. Leave the old app as it is: what is connected uses it until
you connect that hospital again.

Everybody who runs their own MedVault registers their own: Epic asks that an app's ID isn't passed on. Don't put it in a public
place such as GitHub.

<details>
<summary>By hand: what has to be on Epic's form</summary>

- Application audience **Patients**, automatic client distribution **USCDI v3**.
- These APIs, the **Read** and the **Search** of each, all **(R4)**, and no others: one that isn't in USCDI v3 stops most hospitals from
  accepting the app.

      AllergyIntolerance (Patient Chart)         Medication (Organization Med List)
      Binary (Clinical Notes)                    MedicationDispense (Fill Status)
      Binary (Generated CDAs)                    MedicationRequest (Signed Medication Order)
      Binary (Labs)                              Observation (Assessments)
      Binary (Study)                             Observation (Labs)
      CarePlan (Encounter)                       Observation (SDOH Assessments)
      CarePlan (Longitudinal)                    Observation (SmartData Elements)
      CareTeam (Longitudinal CareTeam)           Observation (Social History)
      Condition (Care Plan Problem)              Observation (Study Finding)
      Condition (Encounter Diagnosis)            Observation (Vital Signs)
      Condition (Health Concerns)                Organization (Organizational Directory)
      Condition (Problems)                       Patient (Demographics)
      Coverage (Patient Insurance Information)   Practitioner (Organizational Directory)
      Device (Implants)                          PractitionerRole (Organizational Directory)
      DiagnosticReport (Results)                 Procedure (Orders)
      DocumentReference (Clinical Notes)         Procedure (SDOH Intervention)
      DocumentReference (Generated CDAs)         Procedure (Surgeries)
      DocumentReference (Labs)                   RelatedPerson (Friends and Family)
      Encounter (Patient Chart)                  RelatedPerson (Proxy)
      Goal (Care Plan Goal)                      ServiceRequest (Community Resource ServiceRequest)
      Goal (Patient)                             ServiceRequest (Orders)
      Immunization (Patient Chart)               Specimen (Patient Chart)
      Location (Organizational Directory)        Provenance   (only Read)
      Media (Study)

- Endpoint URI: the address MedVault shows, letter by letter.
- Terms and Conditions URL: `https://github.com/cwdaniel/medvault/blob/main/TERMS.md`. It says what [every MedVault](../TERMS.md) does with the
  data. If yours does something else, use a page of your own.
- **Can Register Dynamic Clients** on, with **JWT Bearer**: that is what lets MedVault look for new records without another sign-in.
  **Confidential client** off.
- After saving: SMART on FHIR version **R4**, SMART scope version **v2**, **64-character-limited FHIR IDs**.
- The IDs can also be set as `MEDVAULT_EPIC_SANDBOX_CLIENT_ID` and `MEDVAULT_EPIC_CLIENT_ID` in `.env` (without Docker: `config.env`).

</details>

The forms at Epic change now and then. [Mere Medical's guide](https://meremedical.co/docs/getting-started/epic-setup), for another
self-hosted app, describes the same steps in more detail.

## Good to know

- **Without an https address** (`MEDVAULT_PUBLIC_URL`) the hospital can't send your browser back to MedVault. Connecting still works:
  the last page shows an error such as "This site can't provide a secure connection". In its address bar, change `https` to `http`
  and press Enter, or paste its address into MedVault.
- When MyChart asks how long to allow access, the longest choice means the fewest sign-ins. When it has run out, MedVault says so.
- After a check, MedVault says how many records are new and how many the hospital has changed, such as a prescription that has ended.
  For the [journey](journey.md), the AI reads a visit again only if its notes, reports or results are different. If an earlier reading was cut
  short, it goes on with that after the next check, even if nothing is new.
- Some hospitals only allow one look per sign-in. MedVault then says **Connect again** instead of **Check now**.
- What you change or delete in MedVault stays that way; nothing is changed at the hospital.
- **Disconnect** forgets the connection, and deletes what came from it if you want. To take the permission back at the hospital
  too, remove the app in MyChart under linked apps.
- Each connection has its own key, stored in `medvault.db`. Whoever has a copy of that file or of a backup can read these
  records at the hospital until you take the permission back.
- **PDFs and pictures** the hospital keeps with a report or note, such as the PDF of an EKG, come along and are shown with it, if the hospital
  shares them. Epic lets an app read them that is registered for `Binary (Study)`, `Media (Study)`, `Binary (Labs)` and `DocumentReference (Labs)`,
  which the button in the setup ticks. What a PDF says becomes the report's text if it has none. If it is only a picture, the local AI copies the
  words out, and that is marked. The AI doesn't judge a tracing.
- The full images of X-rays, ultrasounds, CTs and MRIs aren't part of this, because Epic doesn't give them to a patient's app. Download them from
  MyChart if your hospital offers that, or ask its radiology department for the DICOM files, and add the ZIP.

What MedVault has no page for can be read too: see [Build on it](develop.md#ask-a-hospital-for-anything).
