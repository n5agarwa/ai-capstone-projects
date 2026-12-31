#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python -m pip wheel --no-deps --wheel-dir "$work" .
cd "$work"
python -m venv env
env/bin/python -I -m pip install ./*.whl playwright==1.55.0
if [[ -z ${CHROMIUM_PATH:-} ]]; then
  env/bin/python -I -m playwright install "$@" chromium
fi
mkdir demo
cd demo
../env/bin/python -I "$root/scripts/wheel_smoke.py"
