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

Your scans, your records and the AI stay on your PC. MedVault only contacts the hospitals you connect, and public sources and hospital websites
about a doctor when you look one up.

> AI output from research models. It misses things and invents things. The
> radiologist's report is the reference — use this to understand your images and
> prepare questions for your doctor.

## Get started

**With Docker** (Windows or Linux, recommended). You need [Docker](https://www.docker.com/products/docker-desktop/), an NVIDIA graphics card and
[Ollama](https://ollama.com):

    ollama pull medgemma:27b
    ollama pull qwen3.6:35b
    docker compose up -d --build

Then [make your login](docs/logins.md) and open http://127.0.0.1:8765.

**Without Docker** (Windows). Install Python 3.12, Node.js and Ollama with the same two models, double-click `setup.bat` once, then `start.bat`.
Phones and computers in your home can then open MedVault too, [with a password](docs/logins.md#other-devices-at-home).

[Install and run](docs/install.md) has the details: what you need, no NVIDIA card, updating, backups and settings.

## Documentation

| | |
|---|---|
| [Install and run](docs/install.md) | Docker or Windows, updating, backups, settings |
| [Logins, people and other devices](docs/logins.md) | a login for everybody, records for the whole family, phones |
| [Connect MyChart](docs/mychart.md) | register your MedVault once, then connect any hospital that uses MyChart |
| [Health records](docs/health-records.md) | visits, test results, changes, files and photos |
| [Journey](docs/journey.md) | what led to what, where you stand, what is still open |
| [Providers](docs/providers.md) | your doctors, their photos, and what is public about them |
| [Prepare for a visit](docs/visits.md) | one page for the doctor, and where it hurts |
| [Scans](docs/scans.md) | import, viewer, 3D, measuring, what the AI can and can't do |
| [Compare scans over time](docs/compare.md) | two dates side by side, and reports as a PDF |
| [Troubleshooting](docs/troubleshooting.md) | when something doesn't work |
| [Build on it](docs/develop.md) | how the code is laid out, reading more from a hospital, tests |

## License

Copyright (C) 2026 Chris Daniel

MedVault is free software under the [GNU Affero General Public License v3.0](LICENSE): you may
use, change and share it, but anyone who shares a changed version, or runs one as a service for
other people, must make their source code available under the same license.

The AI models and tools MedVault works with (MedGemma, Qwen, TotalSegmentator, FreeSurfer's
SynthSeg) come under their own licenses and terms, which apply when you download and use them.
