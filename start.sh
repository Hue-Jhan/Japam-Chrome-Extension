#!/usr/bin/env bash
# Japam: one-command setup + start of the local Romaji server.
#   ./start.sh                         # starts with ReazonSpeech; switch models from the extension popup
#   ./start.sh --engine kotoba-v2      # start with another model (reazonspeech, whisper-small,
#                                      #   kotoba-v2, whisper-turbo, whisper-large)
#   ./start.sh --test                  # run backend tests
#   ./start.sh --setup                 # only install dependencies + models
# Normally you don't need this: after ./install.sh the extension starts the server itself, only while in use.
set -euo pipefail
cd "$(dirname "$0")/server"
export HF_HUB_DISABLE_TELEMETRY=1

PY=""
for c in python3.12 python3.11 python3.13; do
  if command -v "$c" >/dev/null; then PY="$c"; break; fi
done
[ -n "$PY" ] || { echo "Need Python 3.11-3.13 (e.g. sudo dnf install python3.12)"; exit 1; }
command -v ffmpeg >/dev/null || echo "[japam] warning: ffmpeg not found, needed for ahead (in-sync) mode. Install it, e.g. sudo dnf install ffmpeg"

if [ ! -x .venv/bin/python ]; then
  echo "[japam] creating virtualenv with $PY"
  "$PY" -m venv .venv
  .venv/bin/pip install -q --upgrade pip
fi
stamp=.venv/.japam-reqs
want="$(cat requirements.txt requirements-dev.txt)"
if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
  echo "[japam] installing dependencies"
  .venv/bin/pip install -q -r requirements.txt -r requirements-dev.txt
  echo "$want" > "$stamp"
fi
if [ "${1:-}" = "--test" ]; then exec .venv/bin/pytest -q; fi
.venv/bin/python -m japam.models
if [ "${1:-}" = "--setup" ]; then exit 0; fi
exec .venv/bin/python -m japam.server "$@"
