#!/usr/bin/env bash
# Launched by Chrome (native messaging), not meant to be run by hand.
cd "$(dirname "$(readlink -f "$0")")"
export HF_HUB_DISABLE_TELEMETRY=1  # no usage pings to Hugging Face when a model downloads
exec .venv/bin/python -m japam.host "$@"  # Chrome passes the calling extension's origin
