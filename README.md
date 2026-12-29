# MedVault

![MedVault showing a brain MRI: labeled brain structures on the slices, their volumes, and the AI summary](docs/screenshots/medvault.png)

A local, private imaging workstation for your own scans. Point MedVault at the folder
holding an imaging CD's files (or any folder of DICOM images) and it copies them in,
opens them in one dashboard in your browser, and has AI look them over:

- **MedGemma** (through Ollama) reads representative images from every series
  and flags anything worth a closer look, then writes one plain-language summary per study.
- **TotalSegmentator** maps ~117 organs, bones and vessels on CT, measures their
  volumes, checks left/right asymmetry, and draws a coloured organ overlay you can
  click to name structures.
- **One viewer for everything**: CT, MRI, X-ray and fluoroscopy (e.g. swallow study) cine
  loops. No more per-CD viewer programs.
- **Health records**: visits, blood tests, reports and letters from every doctor in one place, straight
  from MyChart, or from downloads, PDFs and photos. The local AI reads them and answers questions about them.
- **Journey**: all your visits as one timeline: what led to what, how each doctor sees it, and what you or they still have to do
- **Prepare for a visit**: describe what's going on in your own words, and the local AI turns it
  into one page your doctor can read quickly.
- **Where it hurts**: tap the spot on a body, say how strong it is and what it feels like. It is printed for the doctor as a numbered chart.
- **For the whole family**: everybody has their own records, behind a login
  ([Keycloak](https://www.keycloak.org/)).

Your scans, your records and the AI stay on your PC. Started with `start.bat`, the other devices in your home can open the
dashboard with a password; otherwise it only listens on `127.0.0.1`. MedVault only contacts the hospitals you connect, and public sources about a doctor when you look one up.

> AI output from research models. It misses things and invents things. The
> radiologist's report is the reference — use this to understand your images and
> prepare questions for your doctor.

---

## Run with Docker (recommended)

You need:
- **Windows** with [Docker Desktop](https://www.docker.com/products/docker-desktop/) (WSL2
  backend), or **Linux** with Docker Engine and the
  [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/).
  An x86-64 PC; Macs are not supported (the FreeSurfer image is x86-64 only).
- An **NVIDIA GPU** with a current driver, for TotalSegmentator. No NVIDIA GPU? See
  [Without an NVIDIA GPU](#without-an-nvidia-gpu).
- [**Ollama**](https://ollama.com) on this PC with the models pulled
  (`ollama pull medgemma:27b` and `ollama pull qwen3.6:35b`), **or** let Docker run one for you
  (below).

Then, in this folder:

    docker compose up -d --build

and make your login (next section). The first build takes a while: the app image is about
10 GB (PyTorch, TotalSegmentator) and the brain-mapping image about 14 GB. After that,
MedVault restarts by itself with Docker; turn on Docker Desktop's *Start when you sign in*
to have it running whenever the PC is on.

### Logins

MedVault asks for a login, and whoever runs it makes them. There is no public sign-up.

1. Look up the admin password, which was made for you at the first start:

       docker compose exec keycloak cat /secrets/admin_password

2. On this PC, open http://127.0.0.1:8780/auth/admin/ and sign in as `admin` with it.
3. Choose the realm **medvault**, then **Users** > **Add user**. Type a username and press **Create**.
   Under **Credentials**, set a password. Leave **Temporary** on to have them choose their own.
4. Open **http://127.0.0.1:8765** and sign in.

**Sign in yourself first.** The first login gets all the scans that are already in MedVault, and is
the server's owner: the only one who can import from folders on the server.

- **People and logins are different things.** One login can keep the records of several people, such as
  your children or parents, who don't need a login themselves. Add and switch people at the top left.
  Under **Manage people** you can share somebody with another login, by username.
- **Two-step codes** can be turned on for a user in the admin screen: under **Required user actions**,
  choose **Configure OTP**.
- **Somebody lost their login, or the wrong one signed in first?** Give their people to another login,
  which must have signed in once:

      docker compose exec app python -m medvault.admin list
      docker compose exec app python -m medvault.admin give "Emma" anna
      docker compose exec app python -m medvault.admin owner anna

- **The login protects the dashboard, not the disk.** The files aren't encrypted, so whoever can read
  this PC's disk or Docker's volumes can read the records.

**Phones and other computers at home:** put MedVault behind your own HTTPS reverse proxy, pointed at
`127.0.0.1:8765`, and set the address people open in `.env`, for example
`MEDVAULT_PUBLIC_URL=https://medvault.example`. The admin screens stay on this PC.

**Only you, on this PC?** Run it without a login. It then answers this PC only:

    docker compose -f docker-compose.yml -f docker-compose.nologin.yml up -d --build

### More on running it

**No Ollama on this PC?** Start one inside Docker too:

    docker compose --profile ollama up -d --build

It downloads the models MedVault uses the first time (about 40 GB).

**Settings:** copy `.env.example` to `.env` and edit it (models, port, auto-AI, ...), then run
`docker compose up -d` again.

**Updating:** `git pull`, then `docker compose up -d --build`.

**Updating from a version without logins:** your records are kept. MedVault first copies its database to
`medvault-before-profiles.db` in the data folder. That copy still holds what you delete later, so remove
it once you're happy with the new version.

**Your data** (copied scans, AI results, the database) lives in a Docker volume called
`medvault_data`, not in this folder, so rebuilding or updating never touches it. Back it up
with (Windows Command Prompt, from any folder; the backup file lands there):

    docker run --rm -v medvault_data:/data -v "%cd%":/backup alpine tar czf /backup/medvault-backup.tgz -C /data .

and restore it into an empty volume with:

    docker run --rm -v medvault_data:/data -v "%cd%":/backup alpine tar xzf /backup/medvault-backup.tgz -C /data

The logins are in two volumes of their own, `medvault_keycloak_db` and `medvault_secrets`. Back those up
the same way, together, with MedVault stopped (`docker compose stop`).

In PowerShell write `-v "${PWD}:/backup"` instead of `-v "%cd%":/backup`; on Linux, `-v "$(pwd)":/backup`.

### Sharing the PC

MedVault shares the CPU and the graphics card with everything else you run:
- Organ and brain mapping use **half your CPU threads** by default (`MEDVAULT_THREADS` in
  `.env`; `MEDVAULT_CPUS` adds a hard ceiling per container).
- Before organ mapping, MedVault unloads the AI models **it** loaded in Ollama (never other
  programs' models) and waits until enough GPU memory is free. While another program holds
  the GPU, Activity says "Waiting for the GPU"; after 30 minutes it skips that step.
- AI models are released 30 seconds after use (`MEDVAULT_OLLAMA_KEEP_ALIVE`).
- When you ask something, MedVault doesn't wait for room: what doesn't fit on the graphics card runs from normal memory,
  which is slower. Closing games and other AI programs makes answers faster.
- A study is mapped first, then MedGemma reads it, so the two never share the GPU.

### Ollama on this PC isn't found

MedVault in Docker reaches the Ollama on this PC at `host.docker.internal:11434`. If the
status chip says Ollama is offline while Ollama is running, Ollama is only listening to
programs on the PC itself: set the environment variable `OLLAMA_HOST=0.0.0.0` for Ollama
(Windows: *Edit the system environment variables*, then restart Ollama; Linux:
`systemctl edit ollama`). On Linux this is always needed.

### Without an NVIDIA GPU

    docker compose -f docker-compose.yml -f docker-compose.cpu.yml up -d --build

TotalSegmentator then runs on the CPU in its faster, lower-resolution mode: minutes per scan
instead of seconds. The AI models need a capable GPU or a lot of patience either way.

---

## Run without Docker (Windows)

1. **Python 3.12** — install from python.org and tick **"Add python.exe to PATH"**.
2. **Ollama** — install it, pull `medgemma:27b` (and `qwen3.6:35b` for the Assistant), and
   make sure it is running.
3. **Node.js 20+** — from nodejs.org (to build the dashboard).
4. **Double-click `setup.bat`.** It creates a private Python environment, installs PyTorch
   for NVIDIA RTX 50-series cards (CUDA 12.8), TotalSegmentator, DICOM decoders and the app,
   and builds the dashboard. At the end it should print `CUDA available: True` and your GPU.
5. **Double-click `start.bat`.** Your browser opens at http://127.0.0.1:8765. There is no login this way.

**Phones and other computers at home:** MedVault's window shows the address to open, such as `http://192.168.1.20:8765`, and
the password it asks for there. A device stays signed in for 30 days.
- **Everybody with the password sees every profile** and can change and delete things. For a login per person, use
  [Docker](#run-with-docker-recommended).
- **Your own password:** set `MEDVAULT_HOME_PASSWORD` in `config.env`. **Only this PC:** set `MEDVAULT_HOST=127.0.0.1` there.
- **It doesn't open?** Windows asks once whether Python may use the network: allow it. A VPN on either device, or a guest
  Wi-Fi, can also keep them apart.
- **It isn't encrypted** (`http`), so use it only on a network you trust, and don't forward the port on your router.

Optional: `install_autostart.bat` starts MedVault every time you log in (start.bat only;
with Docker, Docker restarts it). For brain detail without running MedVault itself in Docker,
start just the SynthSeg service: `docker compose up -d synthseg` (see [Brain detail](#brain-detail-synthseg)).

### Check the status chips (top of the dashboard)

| Chip | Meaning |
|---|---|
| **Vision: medgemma:27b** (green) | MedGemma can read images. |
| **Vision model: check** (amber) | Hover it. Most likely your `medgemma:27b` tag is the text-only build. Fix: `ollama pull medgemma:4b`, then set `MEDVAULT_VISION_MODEL=medgemma:4b` (`.env` with Docker, `config.env` without; keep 27b as `MEDVAULT_TEXT_MODEL` for summaries) and restart. |
| **Assistant: qwen3.6:35b** (green) | The tool-calling model behind the **Assistant** tab is installed. |
| **Assistant: no model** (amber) | Run `ollama pull qwen3.6:35b` (or set `MEDVAULT_TOOL_MODEL` to any installed model that has Ollama's "tools" capability) and restart. |
| **Ollama offline** (red) | Start Ollama. With Docker, see [Ollama on this PC isn't found](#ollama-on-this-pc-isnt-found). |
| **TotalSegmentator** | Installed and ready. The first CT run downloads its models (~1–2 GB). |

---

## Using it

**Import:** click **Import a folder of scans** (sidebar), then **Choose folder…** and pick
the folder that holds the images: a CD in the drive, a copied CD, a USB stick or a download.
Your browser sends the scan files to MedVault (the CD's own viewer program and other
non-image files are left out) and MedVault copies them in, sub-folders included. The
Activity panel (bottom left) then shows the import, then the AI job.

Below that, **browse folders MedVault can see** imports straight from a folder without
uploading: without Docker that is any folder on this PC; with Docker it is the `import`
folder next to this README (copy very large collections there first).

If the name or birth date on a disc isn't that of the person who is open, MedVault asks whose scans
they are. A study that ended up with the wrong person can be moved with the button at its top right.

**Health records** (sidebar): press **Connect MyChart** ([more about it](#connect-mychart)), or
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

**Visits** has every visit, and a page for each with all that belongs to it: who was there, the results next to the ones before and
since, reports, notes, medicines, and scans of that day. Every result and note also leads back to its visit. MyChart says which
visit something belongs to. Where it doesn't, MedVault goes by the day, if only one visit fits, and marks it **same day**. For records
fetched before MedVault asked for this, press **Check now** next to the hospital. Point at a doctor's name, or tap it, for a card about them.

**Coming up** has the visits that are still ahead. Epic doesn't let a patient's app read appointments, so MedVault takes them from the health summary
your hospital writes, if it lists them there and your MedVault is registered for it, and from summaries you add as files. For the others, press **Add an upcoming visit**,
or add the calendar file (.ics) your portal offers for an appointment. Open one to collect notes and questions for it until the day. At the visit, tick what you
asked and write down the answer. When the hospital reports the visit afterwards, your notes move to it.

**What to ask about this visit** has the local AI read the visit with its notes and results, and propose questions, sorted by
what shouldn't wait, what is for the next visit, and what a message is enough for. The ones you keep go to an upcoming visit, or become a page under **Prepare for a visit**.
The AI can sort them wrong: if something worries you, call.

**Noticed in new results:** whenever results come in, MedVault compares them with the earlier ones and tells you in the app: "Noticed
an increase in LDL Cholesterol", with the numbers. It speaks up when a result leaves its normal range or is back in it, makes a big step, or
keeps moving one way. Written reports, such as an EKG or an X-ray, are compared by the local AI with the last one of the same kind, and shown side by side: what each report says about the same thing, and the difference.
Every report lists the sides of a size in its own order, so MedVault sorts them largest first and does the math itself, not the AI. A connected hospital
is asked once a day while MedVault runs; **Check now** asks at once. It only counts results of the last 60 days, and it can miss
something. The rules are in `medvault/records/watch.py`.

**Test results** shows what belongs together in one table with a column for each date: the intervals and axes of an EKG, a blood count, a
cholesterol panel, blood pressure and the like. Press a name for its chart, or **Show all charts** for all of them on one timeline. Hospitals name and
send an EKG in different ways, some only in the text of the report, and MedVault finds its values in each (`medvault/records/ekg.py`). **What the
values mean** explains them. **One by one** lists every test on its own. Each says what has changed: up or down from the last one, rising or falling
several times in a row, back in the range. MedVault works that out itself, not the AI. Tick single tests to see them on one timeline, or to get
questions about them. **Medicines and conditions** offers to copy
what the files say into **Health info**. The Assistant can look all of it up: "what did the cardiologist say
in March?", "how has my cholesterol changed?". MedVault only talks to the hospitals you connect, and only reads
there: nothing about you is sent to them or to anybody else.

**Providers** lists every doctor in the records, with their NPI, specialty, office and phone. A connected hospital says
these itself if your MedVault is registered for it. For the others, pick every state they work in and press **Look them up**: MedVault asks the
US government's [public list of providers](https://npiregistry.cms.hhs.gov/). It sends a provider's name and the states, nothing about
you. Where several people have the name, you choose.
A card can also be looked up on its own, with another spelling if need be. **Visits and notes** on it shows every visit with that provider,
every note they wrote, and what else has their name on it.

**About them,** on a provider's card, puts together what is public. **Their own pages** on the hospitals' websites
are found by NPI or name, with what they link to: photo, training with years, certifications, languages, offices, e-mail,
and the reviews the hospital publishes. **Get everybody's photo** does this for all of them, slowly, as the websites ask.

**Hospital websites,** at the top of the same page, is where you say which ones. Type the address of a hospital, such as `www.hospital.org`, or press
one that your MyChart already knows. MedVault looks for the list of doctors that the website publishes for search engines, and otherwise for the search
on its "find a doctor" page. If it finds neither, search for a doctor called Smith on that website and paste the address of the results.
Some hospitals turn programs away. Then MedVault says so, and you can still paste the address of a provider's page on another website on their card.
Each person has their own list of hospitals. These websites only see that somebody opens the pages of your providers, or searches for their names.

It also asks official sources: when and where they graduated, since when they have had an NPI, what drug and device companies paid them and for which
products (Open Payments), government grants (NIH), clinical trials, publications, hospitals and their ratings, what they do and prescribe
most under Medicare, and whether they are barred from it. It takes about ten seconds (longer
the first time: Medicare's list of clinicians is 235 MB) and is kept, and the Assistant can use it. The sources get
the provider's NPI, or name and city or state. Reviews are links: the review sites don't let apps fetch them.

**Everything else** has the rest of what MyChart shares: insurance, care
plans, implants, pharmacy fills, referrals and more.

**Prepare for a visit** (sidebar): write what's going on the way you'd say it, and press **Write the
page**. The AI only puts your words in order: main concern, details, what you tried, your questions. It
also lists what the doctor will probably ask that you didn't mention, so you can answer that beforehand.
Medications and allergies are copied from **Health info**, not written by the AI. Check the page, change
what isn't right, and print it or save it as a PDF. Start typing a doctor's name to pick one from your records; any other name is fine too.
**Let the AI find questions in my records** looks through your history with that doctor, or one earlier visit.

**Viewer:**
- Mouse wheel or arrow keys: move through slices/frames
- Right-click + drag: brightness (up/down) and contrast (left/right)
- Window buttons for CT: Soft, Liver, Bone, Lung, Brain
- ▶ / Space: play (useful for swallow-study loops)
- Amber ticks on the slider = images MedGemma flagged; `f` jumps to the next one
- **Organ overlay** (CT, after TotalSegmentator): `o` toggles it; click anywhere to name the structure

**Right-hand panel:**
- **Assistant** — type what you want in plain words and it works the viewer for you: "open my
  newest brain MRI", "how big is my left hippocampus?", "show only the ventricles in 3D", "find
  abnormalities", "how has my liver volume changed?", or click a spot and ask "how big is this?".
  Every number comes from a measuring tool (never from the model's memory) and the steps it took
  show under each answer. Things it finds are saved as coloured, measured regions, so they show
  up in 3D and Fly and are tracked over time like any measurement. Each answer keeps cards of
  what it did: the scan it opened (click to go back to exactly that view) and a picture of every
  region it found or measured (click to open it). They stay in the conversation, so a result from
  last week is one click away. **Ask the AI** (left menu) is
  the same assistant at full size. Abnormality finding uses TotalSegmentator's free lesion models:
  lung nodules, kidney cysts, liver lesions, brain bleeds and fluid around the lungs / heart on CT,
  liver lesions on abdominal MRI. There is no tumor finder for brain MRI, spine MRI or X-rays, and
  the assistant says so instead of guessing.
- **AI notes** — MedGemma's per-image notes, flagged ones first. Click to jump.
- **Organs** — volume table, asymmetry warnings, organs not found. Click a row to jump to where it's largest.
- **Ask** — ask MedGemma about the exact image on screen ("anything unusual about the left kidney here?").
- **Info** — scan details.

**Hide series** hides scouts/localizers and duplicate reformats so the AI skips them.
**Print summary** prints the study's AI summary.

### Journey

**Journey** in the sidebar shows how everything hangs together. Say how you would tell it, if you like, and press **Make my journey**. The AI on
your server then reads every visit with its notes and reports once, in the background. With many visits that can take hours. It waits while you
chat with the AI, you can pause it, and later it only reads what is new.

- **Where I stand** comes first: for each problem what the doctors think it is, what was ruled out and tried, what you are waiting on and the next
  step. Above that is what came in since your last visit.
- **The story** starts with a timeline. It has a row for each health problem and a mark for each visit or test at its true date. The curved lines
  show what led to what, and booked visits are dashed. Drag to move, scroll or pinch to zoom, or drag the window in the strip below. A mark with a
  number is several visits close together: press it to zoom in. Press any other mark to see what came out of it, what it came from, what it led to
  and what was asked for. You can also search it, look at one problem only, or let it fill the window.
  Below it are the turning points of a problem with their dates, where it stands now, and what your records don't answer.
- **What's been checked** lists what could be behind a problem: what doctors think it is, what was ruled out and by whom, and what was named and never
  settled. It also has every test with what it was for and what it showed, what was tried, and what was asked for and isn't done. "Ruled out" is only
  there if a doctor or a report wrote so, with their words.
- **Still open** lists what was asked for in the last two years, on the doctors' side and on yours: referrals, tests, follow-ups, results. It says
  whether that is done, booked, not due yet, or whether there is nothing about it since. What you did elsewhere looks open, so tick it off.
- **How your doctors see it** sums up what each doctor thinks, with the words from their note. That is their view, not a verdict.
- **Every date** is the whole timeline.

Dates come from the records and never from the AI. Each sentence opens the record it comes from. What a doctor thinks or asked for is left out if the
quote isn't in the note. The rest can still be wrong, so check what matters. In **Ask the AI**, ask for a timeline, for what was missed, or for
what a doctor thinks.

**"See PHQ-9 flowsheet"**: some records only say where a result is written down. MedVault looks for it among your records and shows it there, such as
"PHQ-9: 4 of 27, none to minimal". If the hospital didn't share it, it says so, and what to ask the office for.

### Where it hurts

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

### What to expect

| Study | What runs | How useful |
|---|---|---|
| CT (abdomen, pelvis, chest) | TotalSegmentator + MedGemma | Best coverage. Organ map, volumes and asymmetry are solid; lesion detection from MedGemma is hit-and-miss. |
| MR brain | MedGemma on sampled slices of each sequence, SynthSeg brain map | Decent for obvious things; subtle findings will be missed. |
| X-rays | MedGemma on every view | Rough first pass. |
| Fluoroscopy (e.g. swallow studies) | MedGemma on sampled frames | Weakest — the study is about motion over time. Use the viewer's play button; trust the report. |

The most useful workflow: open your radiologist's report next to MedVault, find each
thing the report mentions, and use **Ask** on those images.

---

## Brain detail (SynthSeg)

For a brain MRI, MedVault can make a detailed brain map with FreeSurfer's **SynthSeg**: the
lobes of each hemisphere (frontal, parietal, temporal, occipital, cingulate gyrus, insula) and
the deep structures - left/right lateral ventricles, 3rd and 4th ventricle, the fluid around
the brain (CSF), thalamus, caudate, putamen, pallidum, hippocampus, amygdala, accumbens,
ventral diencephalon, cerebral white matter, cerebellum and brainstem - with a volume for each.
The ventricles and CSF are marked "fluid space (CSF)": that is where the fluid in and around
the brain is. For now MedVault stores the map and the volumes; showing them in the 3D view
(names on hover, "Show only...") comes with the next 3D update.

SynthSeg runs in Docker, **only on this PC**: no scan leaves the computer.

1. With Docker it is already part of `docker compose up -d --build`. Without Docker, install
   Docker Desktop and run once in this folder:

       docker compose up -d synthseg

   The first time this downloads the FreeSurfer 8.2 image (about **14 GB**, so allow time and
   disk space) and builds the small MedVault service on top of it. It restarts by itself with
   Docker after that.
2. Give Docker enough memory: SynthSeg's detailed mode (robust + parcellation) needs several GB.
   In Docker Desktop allow the WSL2 VM **at least 8 GB** (Docker Desktop uses WSL2's limit:
   put `[wsl2]` and `memory=12GB` in `%UserProfile%\.wslconfig`, then run `wsl --shutdown`
   and restart Docker Desktop).
3. Check it is running: open http://127.0.0.1:8771/health - it should say `"ok": true`.
4. In MedVault press **Run AI** on a brain MRI study: when the service is running, Run AI (and
   the automatic analysis after an import) maps brain detail for the study's main 3D MR series.
   On the CPU it takes a few minutes per brain; progress is in the Activity panel. Nothing else
   is needed (the app also has an API endpoint for one series, used by the upcoming 3D view;
   you don't need it).

Notes:
- It runs on the CPU on purpose: the TensorFlow version inside FreeSurfer 8 does not support
  RTX 50-series cards. Set `SYNTHSEG_THREADS=8` (for example, in `.env`) to use fewer
  cores; the default is all of them.
- No FreeSurfer license should be needed for SynthSeg. If the service ever reports a license
  error, get the free license at https://surfer.nmr.mgh.harvard.edu/registration.html, save it
  as `docker\synthseg\license\license.txt` and run `docker compose restart synthseg`.
- Only MR series that can be shown in 3D, from a brain/head study, are mapped. The map is
  made from the same 3D volume the viewer shows and lined up with it exactly.
- Stop it with `docker compose down`; MedVault simply stops offering brain detail.

## Comparing scans over time

MedVault can line up the same kind of scan from different dates (for example a brain FLAIR from 2024 and from 2026, or two chest X-rays) so you can flip between them and bring the pictures to your doctor.

**Prepare a pair.** Click **Compare over time** in the sidebar. Pairs MedVault found in your library are listed on the left under "Found in your library". Press **Prepare** on one. MedVault rotates and shifts the older scan onto the newest one; 3D scans take a few minutes, 2D stacks and X-rays seconds. The newest date is always the reference: older dates are on the left (blue labels), the newest on the right (amber). Only like is compared with like: the same sequence, and pre-contrast is never paired with post-contrast. Two related but not identical techniques (GRE and SWI) are marked "related technique, not identical".

**Look at it.** Choose **Side by side**, **Overlay** (with a fade slider or **Flicker**) or **Difference**. The wheel, arrow keys or slider move every picture together. Right-drag changes brightness and contrast for all panes. Every picture is labelled with its date, sequence and scanner (manufacturer, model, field strength).

**The alignment badge.** After preparing, the right-hand panel says "Alignment looks good" or "Alignment may be off", with a score from 0 to 1. The score compares the outlines of the two scans (their edges) inside the head, so it is not fooled by different brightness. It reads "may be off" when the score is low, or when the older scan covers less than half of the newer one (there is nothing to match against over the rest). If it says to prepare the comparison again (it was made by an older version of MedVault), press **Prepare again**. You can always overrule it with **Looks good** / **Looks off**.

**Differences between scanners are not changes.** Different machines and field strengths (1.5T vs 3T) give different brightness and contrast, so MedVault matches the brightness before comparing and says so in the report. The colours on a Difference picture show where the brightness differs after matching; they are a guide, not a measurement. **ADC maps are never brightness-matched**, since their values are measurements; their differences are shown in x10^-3 mm2/s. 2D stacks are never invented between slices: the older side shows its nearest real slice, and a note appears when it is some millimetres away.

**AI comparison.** **Compare with AI** asks the local vision model to describe the two images. It is a description, not a diagnosis, and it can be wrong.

**Add slices and export the PDF.** Write an optional note, then press **Add to report**: pick a report or start a new one. Open **Reports** in the sidebar to see your report: edit the title and "About this appointment / my questions", add notes, reorder or remove slices, then press **Download PDF**. The PDF has a cover page (the studies and scanners compared), one block per slice, a colour legend on difference pictures, and a footer on every page. Nothing leaves your PC except the file you download and hand over yourself.

## Connect MyChart

MedVault can get visits, notes, results, medicines, allergies, conditions, vaccines, procedures, your providers and everything
else MyChart shares straight from any hospital that uses it, and look for new ones every day. Everybody connects their own MyChart, or that of
a child or parent they have access to. The password is typed on the hospital's own page; MedVault never sees it.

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
- Terms and Conditions URL: `https://github.com/cwdaniel/medvault/blob/main/TERMS.md`. It says what [every MedVault](TERMS.md) does with the
  data. If yours does something else, use a page of your own.
- **Can Register Dynamic Clients** on, with **JWT Bearer**: that is what lets MedVault look for new records without another sign-in.
  **Confidential client** off.
- After saving: SMART on FHIR version **R4**, SMART scope version **v2**, **64-character-limited FHIR IDs**.
- The IDs can also be set as `MEDVAULT_EPIC_SANDBOX_CLIENT_ID` and `MEDVAULT_EPIC_CLIENT_ID` in `.env` (without Docker: `config.env`).

</details>

The forms at Epic change now and then. [Mere Medical's guide](https://meremedical.co/docs/getting-started/epic-setup), for another
self-hosted app, describes the same steps in more detail.

- **Without an https address** (`MEDVAULT_PUBLIC_URL`) the hospital can't send your browser back to MedVault. Connecting still works:
  the last page shows an error such as "This site can't provide a secure connection". In its address bar, change `https` to `http`
  and press Enter, or paste its address into MedVault.
- When MyChart asks how long to allow access, the longest choice means the fewest sign-ins. When it has run out, MedVault says so.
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

### Build on it

Your MedVault can read whatever Epic shares with a patient's app, also what it has no page for. Ask it for anything by its
[FHIR name](https://fhir.epic.com/Specifications), and it passes on the hospital's answer:

    curl -H "X-Profile: 1" "http://127.0.0.1:8765/api/mychart/1/fhir/Goal"
    curl -H "X-Profile: 1" "http://127.0.0.1:8765/api/mychart/1/fhir/Observation?category=social-history"
    curl -H "X-Profile: 1" "http://127.0.0.1:8765/api/mychart/1/fhir/Practitioner/{id}"

`X-Profile` is the number of the person, and the number after `mychart/` that of the connection: `/api/me` and `/api/mychart` list
them. A name alone gives all of that person's, page after page, as one list. It only reads, and it needs a hospital that allows lasting
access. With logins on, call it from a page where you are signed in to MedVault.

`/api/records` has everything MedVault keeps, from all hospitals together. To have MedVault fetch one more kind of thing by itself, add a
line to `KINDS` in `medvault/mychart/extras.py`: it shows up under **Everything else**, in the search and for the AI.

What Epic doesn't give a patient's app isn't there: messages with your doctors, making appointments, and the images of scans.

---

## Files and settings

- **With Docker:** everything is in the `medvault_data` volume (see backup above); settings in `.env`.
- **Without Docker:** everything is stored in `C:\MedVault` (change with `MEDVAULT_DATA` in
  `config.env`): `library\` (copied DICOMs), `results\` (organ maps), `records\` (the files you added to Health records),
  `medvault.db`. After updating MedVault, run `setup.bat` again.
  `config.env` has all the settings (models, auto-AI, slices per series).
- **Remove** on a study deletes MedVault's copy only, never the folder you imported from.
- The dashboard lives in `web\` (Next.js + shadcn/ui). It's built into `web\out`, which
  MedVault serves; you only need Node.js to rebuild it. After changing anything in `web\`,
  run `build_ui.bat` (or rebuild the Docker image), then restart MedVault. For live editing,
  start MedVault, then run `npm run dev` in `web\` and open http://localhost:3000.
- Drag the bars between panels to resize them; MedVault remembers the sizes in your browser.

## Troubleshooting

- **"CUDA available: False"** after setup: run `setup.bat` again; it force-reinstalls the CUDA build of PyTorch. Make sure your NVIDIA driver is current.
- **Docker: "could not select device driver nvidia"**: Docker can't see the GPU. On Windows update Docker Desktop and the NVIDIA driver; on Linux install the NVIDIA Container Toolkit. Or use the CPU file above.
- **Images show an error / grey:** a rare compression format. The error is in the Info tab, and in `docker compose logs app` (Docker) or the console window (start.bat).
- **TotalSegmentator failed:** the error appears in the Activity panel and the Organs tab. A series with gaps or mixed slice sizes can't be mapped; others in the study still will be.
- **Port in use:** set `MEDVAULT_PORT=8766` in `.env` (Docker) or `config.env` (start.bat).

## Adding more later

The pipeline is in `medvault/analysis.py`. Good next additions:
- **White-matter lesions** (LST-AI) — could run in Docker like SynthSeg.
- **3D/multiplanar views** — open a study's folder from the library in 3D Slicer.

## License

Copyright (C) 2026 Chris Daniel

MedVault is free software under the [GNU Affero General Public License v3.0](LICENSE): you may
use, change and share it, but anyone who shares a changed version, or runs one as a service for
other people, must make their source code available under the same license.

The AI models and tools MedVault works with (MedGemma, Qwen, TotalSegmentator, FreeSurfer's
SynthSeg) come under their own licenses and terms, which apply when you download and use them.
