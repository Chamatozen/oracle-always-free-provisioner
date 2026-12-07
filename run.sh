#!/bin/bash
# Oracle Always Free provisioner — PM2 wrapper.
# Creates the venv (if needed), installs requirements and runs provisioner.py.
# Usage:
#   pm2 start run.sh --name oracle-provisioner
#   pm2 save
#   pm2 logs oracle-provisioner
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d venv ]; then
  python3 -m venv venv
fi

./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

exec ./venv/bin/python -u provisioner.py "$@"
