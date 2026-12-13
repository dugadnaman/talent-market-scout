#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
python --version
node --version
python -m pip install -r requirements.lock
npm --prefix web ci --include=dev
npm --prefix web run build
test -s web/out/index.html
