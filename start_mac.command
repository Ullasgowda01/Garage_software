#!/bin/bash
set -e
cd "$(dirname "$0")"
if [ ! -x ".venv/bin/python" ]; then
  echo "The app has not been installed yet. Double-click setup_mac.command first."
  read -r -p "Press Enter to close..."
  exit 1
fi
export FLASK_ENV=development
export SWARNA_GOWRI_DATA_DIR="$(pwd)/instance_dev_test"
mkdir -p "$SWARNA_GOWRI_DATA_DIR/database"
if [ ! -f "$SWARNA_GOWRI_DATA_DIR/database/garage.db" ] && [ -f "$(pwd)/instance/garage.db" ]; then
  cp "$(pwd)/instance/garage.db" "$SWARNA_GOWRI_DATA_DIR/database/garage.db"
fi
echo "Starting SWARNA GOWRI AUTO WORLD..."
echo "DEVELOPMENT TESTING MODE: ENABLED"
echo "Test Data Directory: $SWARNA_GOWRI_DATA_DIR"
( sleep 1; open "http://127.0.0.1:5000" ) >/dev/null 2>&1 &
echo "The app will open at http://127.0.0.1:5000"
echo "Keep this window open while you use the app. Press Ctrl+C to stop."
.venv/bin/python app.py
