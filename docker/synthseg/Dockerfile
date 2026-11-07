# MedVault brain-structure mapping: FreeSurfer's SynthSeg behind a tiny local HTTP service.
# Pinned FreeSurfer release (the image is ~14 GB; downloaded once by `docker compose up -d`).
FROM freesurfer/freesurfer:8.2.0

# Note: don't set FREESURFER_HOME here — the base image sets it to its versioned install
# (e.g. /usr/local/freesurfer/8.2.0-1) and mri_synthseg needs $FREESURFER_HOME/bin/fspython.
ENV SYNTHSEG_PORT=8771 \
    SYNTHSEG_HOST=0.0.0.0 \
    SYNTHSEG_TIMEOUT=3600 \
    # CPU only: TensorFlow must not try (and fail) to use the GPU
    CUDA_VISIBLE_DEVICES="" \
    TF_CPP_MIN_LOG_LEVEL=2 \
    PYTHONUNBUFFERED=1

COPY server.py entrypoint.sh /opt/medvault-synthseg/
RUN sed -i 's/\r$//' /opt/medvault-synthseg/entrypoint.sh \
 && chmod +x /opt/medvault-synthseg/entrypoint.sh

EXPOSE 8771
# fspython is FreeSurfer's bundled interpreter; server.py needs only its standard library
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
  CMD ["/bin/bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/8771 && printf 'GET /health HTTP/1.0\r\n\r\n' >&3 && grep -q '\"ok\": true' <&3"]
ENTRYPOINT ["/opt/medvault-synthseg/entrypoint.sh"]
