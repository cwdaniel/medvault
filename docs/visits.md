# Prepare for a visit

Open **Prepare for a visit** in the sidebar, write what's going on the way you'd say it, and press **Write the
page**. The AI only puts your words in order: main concern, details, what you tried, your questions. It
also lists what the doctor will probably ask that you didn't mention, so you can answer that beforehand.
Medications and allergies are copied from **Health info**, not written by the AI. Check the page, change
what isn't right, and print it or save it as a PDF. Start typing a doctor's name to pick one from your records; any other name is fine too.
**Let the AI find questions in my records** looks through your history with that doctor, or one earlier visit.

A visit that is already in your records has [its own questions](health-records.md#questions-about-a-visit).

## Where it hurts

Open **Where it hurts** in the sidebar and tap the spot on the body, in 3D or on the flat chart from the front and the back. Say how strong
it is, what it feels like, since when, and what makes it better or worse. When that changes, move the slider: MedVault keeps what it was on
which day. **It's gone** takes a mark off the body and keeps it in the list.

- **On the page of a visit**, **Show where it hurts** opens the body in a window of its own with three steps: show it, say it (with sentences made
  from the marks to start with), and ask (common questions about the spot, and those the AI finds in the visits, notes and reports that mention
  it). All of it goes on the page for that visit. At the appointment the same window shows the body next to the questions, to tick off and write
  the answers.
- **Prepare for a visit** prints the marks as a numbered chart with a line about each, and the AI uses them for the rest of the page. For a
  visit about something else, untick **Put where it hurts on the page**.
- **Ask the AI about it** looks in the records and scans for anything that has to do with it.
- At the appointment, open it on a phone or tablet and use **Full screen** to show the doctor.

Left and right are always the patient's own. The areas are practical zones to describe where it hurts, not exact anatomy, and no clinician has
reviewed them. The figures are drawn by `tools/body-models/build.py`, which says what it needs at the top; its results are in `medvault/body` and
`web/public/body`.
