#!/usr/bin/env bash
# Creates the virtualenv (.venv) and installs the dependencies.
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
[ -d .venv ] || "$PY" -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate

python -m pip install --upgrade pip --quiet
pip install -r requirements.txt

echo
echo "Done. Run:  source .venv/bin/activate && python app.py"
