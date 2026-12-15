#!/data/data/com.termux/files/usr/bin/bash
# Start Vinyl Watch on Android (inside the Termux app).
# Then open Chrome on the phone and go to:  http://localhost:5050
cd "$(dirname "$0")"

if [ ! -f .android-ready ]; then
  echo "First start: installing Python and what Vinyl Watch needs (a few minutes)..."
  pkg update -y && pkg install -y python || { echo "Install failed. Check your internet and try again."; exit 1; }
  pip install --prefer-binary requests flask pyyaml || {
    echo "Retrying with build tools..."; pkg install -y clang && pip install requests flask pyyaml || exit 1; }
  touch .android-ready
fi

# Keep running when the screen is off or you switch apps.
command -v termux-wake-lock >/dev/null && termux-wake-lock

echo
echo "  Open Chrome and go to:  http://localhost:5050"
echo "  Keep Termux open in the background. To stop: press CTRL then C here."
echo
python app.py
