# MedVault app image: the dashboard (built with Node) + the Python server with GPU PyTorch and
# TotalSegmentator. Built and started by `docker compose up -d --build` (see docker-compose.yml).

# --- 1. dashboard: web/ -> web/out ---------------------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- 2. server ------------------------------------------------------------------------------
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# PyTorch for the RTX 50-series (CUDA 12.8). The wheels carry their own CUDA runtime: the host
# only needs the NVIDIA driver and Docker's GPU support.
RUN pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128

COPY requirements.txt .
# TotalSegmentator can pull in a CPU-only torch; force the CUDA build back (as setup.bat does).
# No GPU at build time, so check the build string, not cuda.is_available().
RUN pip install -r requirements.txt \
 && (python -c "import torch, sys; sys.exit(0 if torch.version.cuda else 1)" \
     || pip install --force-reinstall --no-deps torch torchvision --index-url https://download.pytorch.org/whl/cu128)

COPY run.py ./
COPY medvault/ ./medvault/
COPY --from=web /web/out ./web/out

# Container defaults (docker-compose.yml passes the user's settings on top):
#   listen on all interfaces inside the container (compose publishes it on 127.0.0.1 only),
#   (MEDVAULT_IN_DOCKER tells MedVault so: without login it won't listen on more than its own PC),
#   data in the /data volume, no browser to open, Browse shows only the /import drop folder,
#   TotalSegmentator's model weights in their own volume so they download once.
ENV MEDVAULT_HOST=0.0.0.0 \
    MEDVAULT_IN_DOCKER=1 \
    MEDVAULT_PORT=8765 \
    MEDVAULT_DATA=/data \
    MEDVAULT_OPEN_BROWSER=0 \
    MEDVAULT_BROWSE_ROOTS=/import \
    TOTALSEG_HOME_DIR=/models/totalseg

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=5)"
CMD ["python", "run.py"]
