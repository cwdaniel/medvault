# MedVault

A local, private imaging workstation for your own scans. Insert an imaging CD and
MedVault copies the images off it, opens them in one dashboard in your browser, and
has AI look them over:

- **MedGemma** (through your Ollama) reads representative images from every series
  and flags anything worth a closer look, then writes one plain-language summary per study.
- **TotalSegmentator** maps ~117 organs, bones and vessels on CT, measures their
  volumes, checks left/right asymmetry, and draws a coloured organ overlay you can
  click to name structures.
- **One viewer for everything**: CT, MRI, X-ray and fluoroscopy (e.g. swallow study) cine
  loops. No more per-CD viewer programs.

Nothing leaves your PC. The dashboard only listens on `127.0.0.1`.

> AI output from research models. It misses things and invents things. The
> radiologist's report is the reference — use this to understand your images and
> prepare questions for your doctor.

---

## Setup (once, about 15 minutes)

1. **Python 3.12** — install from python.org and tick **"Add python.exe to PATH"**.
2. **Ollama** — install it, pull `medgemma:27b`, and make sure Ollama is running.
3. **Unzip** this folder somewhere permanent, e.g. `C:\MedVault-app`.
4. **Double-click `setup.bat`.** It creates a private Python environment, installs
   PyTorch for NVIDIA RTX 50-series cards (CUDA 12.8), TotalSegmentator, DICOM decoders
   and the app. At the end it should print `CUDA available: True` and your GPU name.
5. **Double-click `start.bat`.** Your browser opens at http://127.0.0.1:8765.

Optional: `install_autostart.bat` starts MedVault every time you log in, so a CD is
picked up whenever you insert it.

### Check the status chips (top of the dashboard)

| Chip | Meaning |
|---|---|
| **Vision: medgemma:27b** (green) | MedGemma can read images. |
| **Vision model: check** (amber) | Hover it. Most likely your `medgemma:27b` tag is the text-only build. Fix: `ollama pull medgemma:4b`, then in `config.env` set `MEDVAULT_VISION_MODEL=medgemma:4b` (keep 27b as `MEDVAULT_TEXT_MODEL` for summaries) and restart. |
| **Ollama offline** (red) | Start Ollama. |
| **TotalSegmentator** | Installed and ready. The first CT run downloads its models (~1–2 GB). |
| **Watching CD drives** | Auto-import is on. |

---

## Using it

**Import:** insert a CD. Within a few seconds the Activity panel (bottom left) shows the
import, then the AI job. Discs already in the drive when MedVault starts aren't
auto-imported — use **+ Import** for those, or for folders you've already copied.

**Viewer:**
- Mouse wheel or arrow keys: move through slices/frames
- Right-click + drag: brightness (up/down) and contrast (left/right)
- Window buttons for CT: Soft, Liver, Bone, Lung, Brain
- ▶ / Space: play (useful for swallow-study loops)
- Amber ticks on the slider = images MedGemma flagged; `f` jumps to the next one
- **Organ overlay** (CT, after TotalSegmentator): `o` toggles it; click anywhere to name the structure

**Right-hand panel:**
- **AI notes** — MedGemma's per-image notes, flagged ones first. Click to jump.
- **Organs** — volume table, asymmetry warnings, organs not found. Click a row to jump to where it's largest.
- **Ask** — ask MedGemma about the exact image on screen ("anything unusual about the left kidney here?").
- **Info** — scan details.

**Hide series** hides scouts/localizers and duplicate reformats so the AI skips them.
**Print summary** prints the study's AI summary.

### What to expect

| Study | What runs | How useful |
|---|---|---|
| CT (abdomen, pelvis, chest) | TotalSegmentator + MedGemma | Best coverage. Organ map, volumes and asymmetry are solid; lesion detection from MedGemma is hit-and-miss. |
| MR Brain | MedGemma on sampled slices of each sequence | Decent for obvious things; subtle findings will be missed. |
| X-rays | MedGemma on every view | Rough first pass. |
| Fluoroscopy (e.g. swallow studies) | MedGemma on sampled frames | Weakest — the study is about motion over time. Use the viewer's play button; trust the report. |

The most useful workflow: open your radiologist's report next to MedVault, find each
thing the report mentions, and use **Ask** on those images.

---

## Files and settings

- Everything is stored in `C:\MedVault` (change with `MEDVAULT_DATA` in `config.env`):
  `library\` (copied DICOMs), `results\` (organ maps), `medvault.db`.
- **Remove** on a study deletes MedVault's copy only, never your CD.
- `config.env` has all the settings (models, auto-import, auto-AI, slices per series).
- The dashboard lives in `web\` (Next.js + shadcn/ui). It's built into `web\out`, which
  MedVault serves; you only need Node.js to rebuild it. After changing anything in `web\`,
  run `build_ui.bat`, then restart MedVault. For live editing, start MedVault, then run
  `npm run dev` in `web\` and open http://localhost:3000. The old single-page dashboard is
  still at http://127.0.0.1:8765/classic.
- Drag the bars between panels to resize them; MedVault remembers the sizes in your browser.

## Troubleshooting

- **"CUDA available: False"** after setup: run `setup.bat` again; it force-reinstalls the CUDA build of PyTorch. Make sure your NVIDIA driver is current.
- **Images show an error / grey:** a rare compression format. Tell me the error from the Info tab or the console window.
- **TotalSegmentator failed:** the error appears in the Activity panel and the Organs tab. A series with gaps or mixed slice sizes can't be mapped; others in the study still will be.
- **Port in use:** set `MEDVAULT_PORT=8766` in `config.env`.

## Adding more later

The pipeline is in `medvault/analysis.py`. Good next additions:
- **Brain MRI volumetrics** (SynthSeg) and **white-matter lesions** (LST-AI) — need WSL2/Docker on Windows.
- **3D/multiplanar views** — open `C:\MedVault\library\<study>` in 3D Slicer.
