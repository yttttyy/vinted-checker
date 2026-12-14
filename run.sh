#!/usr/bin/env bash
# Usage: ./run.sh            — real mode (Vinted)
#        VC_DEMO=1 ./run.sh  — demo with fake listings
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
exec uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
