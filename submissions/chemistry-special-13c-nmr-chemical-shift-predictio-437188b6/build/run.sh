#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 || "$1" != "--task" || ! -f "$2" ]]; then
  echo 'usage: run.sh --task /input/nmr-shift-prediction/instruction.md' >&2
  exit 2
fi

export PYTHONNOUSERSITE=1
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=16
export MKL_NUM_THREADS=16
export OPENBLAS_NUM_THREADS=16
export NUMEXPR_NUM_THREADS=16
export TORCH_NUM_THREADS=16

# Deterministic absolute Python interpreter resolution (no conda/shell init required).
PYTHON_BIN=""
for cand in /opt/venv/bin/python /usr/bin/python3 /usr/local/bin/python3 /opt/conda/bin/python3; do
  if [[ -x "$cand" ]]; then
    PYTHON_BIN="$cand"
    break
  fi
done
if [[ -z "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3 || true)"
fi
if [[ -z "$PYTHON_BIN" || ! -x "$PYTHON_BIN" ]]; then
  echo "FATAL: python3 interpreter not found" >&2
  exit 127
fi

mkdir -p /root/code
rm -f -- /root/code/predictions.json /root/code/predictions.json.tmp

exec "$PYTHON_BIN" /opt/solution/predict.py --task "$2" --output /root/code/predictions.json
