# Health records

**Health records** in the sidebar has the visits, test results, medicines and letters of one person, from every doctor, in one place.

## Add records

Press **Connect MyChart** ([more about it](mychart.md)), or
**Add files**, or drop files on the page.
- **With a file from MyChart or another patient portal:** sign in there in your browser, download your health summary or
  visit records, and add the ZIP or XML as it is. The menu is called something else at every hospital: look
  under Sharing Hub, Document Center or Health Summary. MedVault reads visits, notes, lab results,
  medicines, allergies, conditions, procedures and vaccines straight from the file, without the AI. A newer
  download adds what is new. If the file is about somebody else than the person who is open, MedVault asks first.
- **PDFs, photos and text files:** the AI reads them in the background, a few pages at a time. What it found is marked
  **Read by AI** until you have compared it with the original and pressed **It's right**. AI can misread
  a number, above all on a photo.
- **Pictures in a document**, such as the photos of a retina exam: press **Look at the pictures** under **Files** or on the record. MedGemma gets
  the page and each photo on it by itself, larger, and the chat goes on from there. It is an impression, not a diagnosis.
- **A ZIP with scans** (DICOM images) is imported like a folder of scans.
- **Write one down** is for what a doctor said, or anything else you want to keep.

## Visits

**Visits** has every visit, and a page for each with all that belongs to it: who was there, the results next to the ones before and
since, reports, notes, medicines, and scans of that day. Every result and note also leads back to its visit. MyChart says which
visit something belongs to. Where it doesn't, MedVault goes by the day, if only one visit fits, and marks it **same day**. For records
fetched before MedVault asked for this, press **Check now** next to the hospital. Point at a doctor's name, or tap it, for a card about them.

## Upcoming visits

**Coming up** has the visits that are still ahead. Epic doesn't let a patient's app read appointments, so MedVault takes them from the health summary
your hospital writes, if it lists them there and your MedVault is registered for it, and from summaries you add as files. For the others, press **Add an upcoming visit**,
or add the calendar file (.ics) your portal offers for an appointment. Open one to collect notes and questions for it until the day. At the visit, tick what you
asked and write down the answer. When the hospital reports the visit afterwards, your notes move to it.

## Questions about a visit

**What to ask about this visit** has the local AI read the visit with its notes and results, and propose questions, sorted by
what shouldn't wait, what is for the next visit, and what a message is enough for. The ones you keep go to an upcoming visit, or become a page under [Prepare for a visit](visits.md).
The AI can sort them wrong: if something worries you, call.

## What has changed

**Noticed in new results:** whenever results come in, MedVault compares them with the earlier ones and tells you in the app: "Noticed
an increase in LDL Cholesterol", with the numbers. It speaks up when a result leaves its normal range or is back in it, makes a big step, or
keeps moving one way. Written reports, such as an EKG or an X-ray, are compared by the local AI with the last one of the same kind, and shown side by side: what each report says about the same thing, and the difference.
Every report lists the sides of a size in its own order, so MedVault sorts them largest first and does the math itself, not the AI. A connected hospital
is asked once a day while MedVault runs; **Check now** asks at once. It only counts results of the last 60 days, and it can miss
something. The rules are in `medvault/records/watch.py`.

## Test results

**Test results** shows what belongs together in one table with a column for each date: the intervals and axes of an EKG, a blood count, a
cholesterol panel, blood pressure and the like. Press a name for its chart, or **Show all charts** for all of them on one timeline. Hospitals name and
send an EKG in different ways, some only in the text of the report, and MedVault finds its values in each (`medvault/records/ekg.py`). **What the
values mean** explains them. **One by one** lists every test on its own. Each says what has changed: up or down from the last one, rising or falling
several times in a row, back in the range. MedVault works that out itself, not the AI. Tick single tests to see them on one timeline, or to get
questions about them.

## Medicines, conditions and the rest

**Medicines and conditions** offers to copy what the files say into **Health info**.

**Everything else** has the rest of what MyChart shares: insurance, care
plans, implants, pharmacy fills, referrals and more.

The Assistant can look all of it up: "what did the cardiologist say in March?", "how has my cholesterol changed?". MedVault only talks to the
hospitals you connect, and only reads there: nothing about you is sent to them or to anybody else.

The doctors in the records have [a page of their own](providers.md), and [Journey](journey.md) shows how everything hangs together.
