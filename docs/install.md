# Install and run

MedVault runs with Docker, or on Windows without it.

| | With Docker | Without Docker |
|---|---|---|
| Runs on | Windows and Linux | Windows |
| Login | one for each person | none on this PC, one password for the rest of the home |
| Start | by itself, with Docker | `start.bat` |
| Settings | `.env` | `config.env` |

## With Docker (recommended)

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

Then, in MedVault's folder:

    docker compose up -d --build

and [make your login](logins.md). The first build takes a while: the app image is about
10 GB (PyTorch, TotalSegmentator) and the brain-mapping image about 14 GB. After that,
MedVault restarts by itself with Docker; turn on Docker Desktop's *Start when you sign in*
to have it running whenever the PC is on.

### Ollama in Docker

**No Ollama on this PC?** Start one inside Docker too:

    docker compose --profile ollama up -d --build

It downloads the models MedVault uses the first time (about 40 GB).

### Without an NVIDIA GPU

    docker compose -f docker-compose.yml -f docker-compose.cpu.yml up -d --build

TotalSegmentator then runs on the CPU in its faster, lower-resolution mode: minutes per scan
instead of seconds. The AI models need a capable GPU or a lot of patience either way.

### Updating

`git pull`, then `docker compose up -d --build`.

**Updating from a version without logins:** your records are kept. MedVault first copies its database to
`medvault-before-profiles.db` in the data folder. That copy still holds what you delete later, so remove
it once you're happy with the new version.

### Your data and backups

**Your data** (copied scans, AI results, the database) lives in a Docker volume called
`medvault_data`, not in this folder, so rebuilding or updating never touches it. Back it up
with (Windows Command Prompt, from any folder; the backup file lands there):

    docker run --rm -v medvault_data:/data -v "%cd%":/backup alpine tar czf /backup/medvault-backup.tgz -C /data .

and restore it into an empty volume with:

    docker run --rm -v medvault_data:/data -v "%cd%":/backup alpine tar xzf /backup/medvault-backup.tgz -C /data

The logins are in two volumes of their own, `medvault_keycloak_db` and `medvault_secrets`. Back those up
the same way, together, with MedVault stopped (`docker compose stop`).

In PowerShell write `-v "${PWD}:/backup"` instead of `-v "%cd%":/backup`; on Linux, `-v "$(pwd)":/backup`.

## Without Docker (Windows)

1. **Python 3.12** — install from python.org and tick **"Add python.exe to PATH"**.
2. **Ollama** — install it, pull `medgemma:27b` (and `qwen3.6:35b` for the Assistant), and
   make sure it is running.
3. **Node.js 20+** — from nodejs.org (to build the dashboard).
4. **Double-click `setup.bat`.** It creates a private Python environment, installs PyTorch
   for NVIDIA RTX 50-series cards (CUDA 12.8), TotalSegmentator, DICOM decoders and the app,
   and builds the dashboard. At the end it should print `CUDA available: True` and your GPU.
5. **Double-click `start.bat`.** Your browser opens at http://127.0.0.1:8765. There is no login on this PC. Other devices at home need [a password](logins.md#other-devices-at-home).

Optional: `install_autostart.bat` starts MedVault every time you log in (start.bat only;
with Docker, Docker restarts it). For brain detail without running MedVault itself in Docker,
start just the SynthSeg service: `docker compose up -d synthseg` (see [Brain detail](scans.md#brain-detail-synthseg)).

After updating MedVault, run `setup.bat` again.

## Sharing the PC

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

## Files and settings

- **With Docker:** everything is in the `medvault_data` volume ([backup](#your-data-and-backups)); settings in `.env`: copy `.env.example`, change what you need (models, port, auto-AI, ...), and run
  `docker compose up -d` again.
- **Without Docker:** everything is stored in `C:\MedVault` (change with `MEDVAULT_DATA` in
  `config.env`): `library\` (copied DICOMs), `results\` (organ maps), `records\` (the files you added to Health records),
  `medvault.db`.
  `config.env` has all the settings (models, auto-AI, slices per series).
- **Remove** on a study deletes MedVault's copy only, never the folder you imported from.

Something doesn't work? See [Troubleshooting](troubleshooting.md).
