#!/bin/bash
set -e
cd "$(dirname "$0")"
echo "Setting up SWARNA GOWRI AUTO WORLD Garage Management System..."
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is not installed. Install Python 3.10 or newer from https://www.python.org/downloads/macos/"
  read -r -p "Press Enter to close..."
  exit 1
fi
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' || { echo "Python 3.10 or newer is required."; read -r -p "Press Enter to close..."; exit 1; }
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
mkdir -p instance backups
echo
echo "Setup complete. Double-click start_mac.command to open the garage app."
read -r -p "Press Enter to close..."
