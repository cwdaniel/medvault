#!/bin/bash
# Start the MedVault SynthSeg HTTP service inside the FreeSurfer image.
set -e
export FREESURFER_HOME="${FREESURFER_HOME:-/usr/local/freesurfer}"
# FreeSurfer's environment (PATH, its bundled python, ...). Not fatal if the image already set it.
if [ -f "$FREESURFER_HOME/SetUpFreeSurfer.sh" ]; then
  # shellcheck disable=SC1091
  source "$FREESURFER_HOME/SetUpFreeSurfer.sh" >/dev/null 2>&1 || true
fi
# Optional FreeSurfer license (docker/synthseg/license/license.txt on the host). mri_synthseg
# is not expected to need it, but if a FreeSurfer tool asks for one, this is where it is found.
if [ -z "$FS_LICENSE" ] && [ -f /license/license.txt ]; then
  export FS_LICENSE=/license/license.txt
fi
# FreeSurfer's own python (stdlib is all server.py needs); fall back to any python3.
for py in "$FREESURFER_HOME/bin/fspython" "$FREESURFER_HOME/python/bin/python3" "$(command -v python3)"; do
  if [ -n "$py" ] && [ -x "$py" ]; then
    exec "$py" /opt/medvault-synthseg/server.py
  fi
done
echo "synthseg: no python interpreter found in the image" >&2
exit 1
