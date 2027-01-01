# Scans

CT, MRI, X-ray and fluoroscopy, from a disc, a download or a folder.

## Import

Click **Import a folder of scans** (sidebar), then **Choose folder…** and pick
the folder that holds the images: a CD in the drive, a copied CD, a USB stick or a download.
Your browser sends the scan files to MedVault (the CD's own viewer program and other
non-image files are left out) and MedVault copies them in, sub-folders included. The
Activity panel (bottom left) then shows the import, then the AI job.

Below that, **browse folders MedVault can see** imports straight from a folder without
uploading: without Docker that is any folder on this PC; with Docker it is the `import`
folder in MedVault's own folder (copy very large collections there first).

If the name or birth date on a disc isn't that of the person who is open, MedVault asks whose scans
they are. A study that ended up with the wrong person can be moved with the button at its top right.

**Run AI on this study** starts the AI by hand. Otherwise it starts by itself after an import.

## The viewer

- Mouse wheel or arrow keys: move through slices/frames
- Right-click + drag: brightness (up/down) and contrast (left/right)
- Window buttons for CT: Soft, Liver, Bone, Lung, Brain
- ▶ / Space: play (useful for swallow-study loops)
- Amber ticks on the slider = images MedGemma flagged; `f` jumps to the next one
- **Organ overlay** (CT, after TotalSegmentator): `o` toggles it; click anywhere to name the structure

- **Boxes around what the AI found**: `h` toggles them
- **Tag** (`t`) and **Measure** (`m`): see [below](#measure-and-mark)

**Hide series** hides scouts/localizers and duplicate reformats so the AI skips them.
**Print summary** prints the study's AI summary.

## The panel on the right

- **Assistant** — type what you want in plain words and it works the viewer for you: "open my
  newest brain MRI", "how big is my left hippocampus?", "show only the ventricles in 3D", "find
  abnormalities", "how has my liver volume changed?", or click a spot and ask "how big is this?".
  Every number comes from a measuring tool (never from the model's memory) and the steps it took
  show under each answer. Things it finds are saved as coloured, measured regions, so they show
  up in 3D and Fly and are tracked over time like any measurement. Each answer keeps cards of
  what it did: the scan it opened (click to go back to exactly that view) and a picture of every
  region it found or measured (click to open it). They stay in the conversation, so a result from
  last week is one click away. **Ask the AI** in the sidebar is
  the same assistant at full size. Abnormality finding uses TotalSegmentator's free lesion models:
  lung nodules, kidney cysts, liver lesions, brain bleeds and fluid around the lungs / heart on CT,
  liver lesions on abdominal MRI. There is no tumor finder for brain MRI, spine MRI or X-rays, and
  the assistant says so instead of guessing.
- **AI notes** — MedGemma's per-image notes, flagged ones first. Click to jump.
- **Organs** — volume table, asymmetry warnings, organs not found. Click a row to jump to where it's largest.
- **Ask** — ask MedGemma about the exact image on screen ("anything unusual about the left kidney here?").
- **Info** — scan details.

- **Tags** and **Measurements** — what you marked and measured in this study.

Drag the bars between panels to resize them; MedVault remembers the sizes in your browser.

## In 3D

**3D view** is above the images of a CT or MRI that can be shown that way. Drag to turn it.
- **Slices + 3D** puts the three slice directions next to it, **Render only** takes them away.
- **Explore** cuts into the scan from the front, the side or the top, and shows where the slices are.
- **Map structures** finds organs, bones and muscles with TotalSegmentator, **Brain detail** the parts of the brain with [SynthSeg](#brain-detail-synthseg).
  They are coloured then, and you can show only some of them.

**Fly** moves through the scan like a camera, in one to four views. Hold the right mouse button to look around and use `W` `A` `S` `D` to
move, `Q` and `E` for down and up; on a touch screen drag, pinch, and use two fingers to pan. Click a structure for its name and volume. **Spread** slides the
structures apart. You can keep a view to come back to, or take a full-size picture for a report. `?` shows all controls.

**Tilted CTs:** some head CTs are taken with the scanner tilted. MedVault puts each slice back where it was taken, so the 3D view, organ sizes, measurements and comparisons are right. If you analysed or compared such a scan with an older version, analyse or compare it again.

## Measure and mark

**Measure** has a ruler, two diameters, an angle, an area, the brightness inside an area, and a volume. In Fly you can measure on what you see. The same spot
can be measured on a scan from another date; its position is approximate, so check it on the image.

**Tag** pins a note to a spot: click for a point, or press and drag to outline it. A tag can have a question for your doctor, and their answer.
**Questions** in the sidebar has all of them together for the appointment.

**Add to report…** puts a measurement, a tag or a picture into [a report](compare.md#reports).

## What to expect

| Study | What runs | How useful |
|---|---|---|
| CT (abdomen, pelvis, chest) | TotalSegmentator + MedGemma | Best coverage. Organ map, volumes and asymmetry are solid; lesion detection from MedGemma is hit-and-miss. |
| MR brain | MedGemma on sampled slices of each sequence, SynthSeg brain map | Decent for obvious things; subtle findings will be missed. |
| X-rays | MedGemma on every view | Rough first pass. |
| Fluoroscopy (e.g. swallow studies) | MedGemma on sampled frames | Weakest — the study is about motion over time. Use the viewer's play button; trust the report. |

The most useful workflow: open your radiologist's report next to MedVault, find each
thing the report mentions, and use **Ask** on those images.

## Brain detail (SynthSeg)

For a brain MRI, MedVault can make a detailed brain map with FreeSurfer's **SynthSeg**: the
lobes of each hemisphere (frontal, parietal, temporal, occipital, cingulate gyrus, insula) and
the deep structures - left/right lateral ventricles, 3rd and 4th ventricle, the fluid around
the brain (CSF), thalamus, caudate, putamen, pallidum, hippocampus, amygdala, accumbens,
ventral diencephalon, cerebral white matter, cerebellum and brainstem - with a volume for each.
The ventricles and CSF are marked "fluid space (CSF)": that is where the fluid in and around
the brain is. The **3D view** and **Fly** show the map under **Brain detail**,
and the **Organs** tab has the volumes.

SynthSeg runs in Docker, **only on this PC**: no scan leaves the computer.

1. With Docker it is already part of `docker compose up -d --build`. Without Docker, install
   Docker Desktop and run once in MedVault's folder:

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
   On the CPU it takes a few minutes per brain; progress is in the Activity panel.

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
