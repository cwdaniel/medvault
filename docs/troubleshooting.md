# Troubleshooting

## The status chips at the top of the dashboard

| Chip | Meaning |
|---|---|
| **Vision: medgemma:27b** (green) | MedGemma can read images. |
| **Vision model: check** (amber) | Hover it. Most likely your `medgemma:27b` tag is the text-only build. Fix: `ollama pull medgemma:4b`, then set `MEDVAULT_VISION_MODEL=medgemma:4b` (`.env` with Docker, `config.env` without; keep 27b as `MEDVAULT_TEXT_MODEL` for summaries) and restart. |
| **Assistant: qwen3.6:35b** (green) | The tool-calling model behind the **Assistant** tab is installed. |
| **Assistant: no model** (amber) | Run `ollama pull qwen3.6:35b` (or set `MEDVAULT_TOOL_MODEL` to any installed model that has Ollama's "tools" capability) and restart. |
| **Ollama offline** (red) | Start Ollama. With Docker, see [below](#ollama-on-this-pc-isnt-found). |
| **TotalSegmentator** | Installed and ready. The first CT run downloads its models (~1–2 GB). |

## Ollama on this PC isn't found

MedVault in Docker reaches the Ollama on this PC at `host.docker.internal:11434`. If the
status chip says Ollama is offline while Ollama is running, Ollama is only listening to
programs on the PC itself: set the environment variable `OLLAMA_HOST=0.0.0.0` for Ollama
(Windows: *Edit the system environment variables*, then restart Ollama; Linux:
`systemctl edit ollama`). On Linux this is always needed.

## Other problems

- **"CUDA available: False"** after setup: run `setup.bat` again; it force-reinstalls the CUDA build of PyTorch. Make sure your NVIDIA driver is current.
- **Docker: "could not select device driver nvidia"**: Docker can't see the GPU. On Windows update Docker Desktop and the NVIDIA driver; on Linux install the NVIDIA Container Toolkit. Or [run it without one](install.md#without-an-nvidia-gpu).
- **Images show an error / grey:** a rare compression format. The error is in the Info tab, and in `docker compose logs app` (Docker) or the console window (start.bat).
- **TotalSegmentator failed:** the error appears in the Activity panel and the Organs tab. A series with gaps, uneven spacing or mixed slice sizes can't be mapped, because its organs would get a wrong size; others in the study still will be.
- **Port in use:** set `MEDVAULT_PORT=8766` in `.env` (Docker) or `config.env` (start.bat).

- **A phone can't open MedVault:** see [Other devices at home](logins.md#other-devices-at-home).
- **A hospital doesn't know your MedVault yet**, or the last page of connecting shows an error: see [Connect MyChart](mychart.md#good-to-know).
