#!/bin/bash
# Start the app on this computer only (http://127.0.0.1:8001). Ctrl+C stops it.
cd "$(dirname "$0")" || exit 1
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt -r requirements-web.txt; }
source .venv/bin/activate
# Demo login for anyone who clones the repo (read-only viewer role).
export DEMO_VIEWER_EMAIL="${DEMO_VIEWER_EMAIL:-dummyacc@heatpump.com}"
export DEMO_VIEWER_PASSWORD="${DEMO_VIEWER_PASSWORD:-Examplepassword}"
python -m uvicorn webapp.main:get_app --factory --host 127.0.0.1 --port 8001
