#!/bin/bash
# Double-click to start Vinyl Watch. Leave the window open while you use it.
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is not installed. Get it from https://www.python.org/downloads/ then try again."
  read -n 1 -s -r -p "Press any key to close."; exit 1
fi
if [ ! -d .venv ]; then
  echo "First start: installing what Vinyl Watch needs (takes a minute)..."
  python3 -m venv .venv || exit 1
fi
./.venv/bin/pip install -q -r requirements.txt || exit 1
./.venv/bin/python app.py
