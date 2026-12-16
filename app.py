#!/usr/bin/env python3
"""
Vinyl Watch - local web app.

Run:   python app.py
Then open http://localhost:5050 (it opens automatically).

Everything stays on your computer: your Discogs token is saved in
settings.json next to this file and is never sent anywhere except Discogs.
"""

import json
import os
import threading
import time
import traceback
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from flask import Flask, jsonify, request, send_file

import watcher

ROOT = Path(__file__).parent
SETTINGS_FILE = ROOT / "settings.json"
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").exists() else "?"
PORT = int(os.environ.get("VINYL_WATCH_PORT", "5050"))

app = Flask(__name__)

import api   # new search API, read from the database: /api/v2/...
app.register_blueprint(api.bp, url_prefix="/api/v2")

import logging
logging.getLogger("werkzeug").setLevel(logging.WARNING)  # hide the page's refresh requests

lock = threading.Lock()
job = {"running": False, "log": [], "started": None, "finished": None, "error": None,
       "last_new": 0}

DEFAULT_SETTINGS = {
    "username": "francois19987",
    "token": "",
    "interval_hours": 0,   # 0 = only when you click "Check now"
    "ntfy_topic": "",
    "disabled_stores": [],
    "browser_mode": False,
}


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    return s


def save_settings(s):
    SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")


def web_log(msg):
    print(msg, flush=True)
    with lock:
        job["log"].append(msg)
        job["log"] = job["log"][-400:]


watcher.log = web_log  # send the checker's progress to the page


def do_run(only=None):
    s = load_settings()
    os.environ["DISCOGS_TOKEN"] = s.get("token", "")
    if s.get("ntfy_topic"):
        os.environ["NTFY_TOPIC"] = s["ntfy_topic"]
    else:
        os.environ.pop("NTFY_TOPIC", None)
    watcher.BROWSER_MODE = bool(s.get("browser_mode"))
    try:
        result = watcher.run(s.get("username"), skip=s.get("disabled_stores", []), only=only)
        with lock:
            job["last_new"] = len(result["new"])
    except Exception as e:
        traceback.print_exc()
        msg = str(e)
        if "401" in msg:
            msg = "Discogs refused the token. Check it in Settings."
        elif "404" in msg and "wants" in msg:
            msg = "Discogs username not found, or the wantlist is private."
        web_log(f"!! {msg}")
        with lock:
            job["error"] = msg
    finally:
        with lock:
            job["running"] = False
            job["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")


def start_run(only=None):
    with lock:
        if job["running"]:
            return False
        job.update(running=True, log=[], error=None, last_new=0,
                   started=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    threading.Thread(target=do_run, args=(only,), daemon=True).start()
    return True


def scheduler():
    """Runs a check every N hours while the app is open (if enabled)."""
    while True:
        time.sleep(60)
        s = load_settings()
        hours = float(s.get("interval_hours") or 0)
        if hours <= 0 or not s.get("token"):
            continue
        last = watcher.load_state().get("last_run")
        due = True
        if last:
            due = datetime.now(timezone.utc) - datetime.fromisoformat(last) >= timedelta(hours=hours)
        if due:
            start_run()


@app.get("/")
def index():
    return send_file(ROOT / "web" / "index.html")


@app.get("/map")
def map_page():
    return send_file(ROOT / "web" / "map.html")


@app.get("/<any('vwsearch.js', 'sw.js', 'manifest.webmanifest', 'icon.svg', 'icon-192.png', 'icon-512.png', 'apple-touch-icon.png'):name>")
def web_asset(name):
    return send_file(ROOT / "web" / name)


@app.get("/api/state")
def api_state():
    s = load_settings()
    state = watcher.load_state()
    last_started = state.get("last_run_started")
    matches = []
    for key, m in state.get("alerted", {}).items():
        if "store" not in m:  # entry from an older version of the script
            continue
        matches.append({**m, "key": key,
                        "is_new": bool(last_started and m.get("first_seen") == last_started)})
    matches.sort(key=lambda m: (m.get("first_seen", ""), m.get("record", "")), reverse=True)
    seen_products, unique = set(), []
    for m in matches:   # several wantlist entries can match the same product: show it once
        k = (m["store"], m.get("url"))
        if k in seen_products:
            continue
        seen_products.add(k)
        unique.append(m)
    matches = unique

    try:
        stores_cfg = yaml.safe_load(watcher.CONFIG_FILE.read_text(encoding="utf-8")).get("stores", [])
    except Exception:
        stores_cfg = []
    status = state.get("store_status", {})
    stores = [{"name": st["name"], "type": st["type"],
               "url": st.get("url") or f"https://www.discogs.com/seller/{st.get('seller')}/profile",
               "enabled": st.get("enabled", True) is not False
                          and st["name"] not in s.get("disabled_stores", []),
               **status.get(st["name"], {})} for st in stores_cfg]

    with lock:
        j = dict(job, log=list(job["log"]))
    return jsonify({
        "version": VERSION,
        "settings": {"username": s["username"], "has_token": bool(s["token"]),
                     "interval_hours": s["interval_hours"], "ntfy_topic": s["ntfy_topic"],
                     "browser_mode": bool(s.get("browser_mode"))},
        "matches": matches,
        "stores": stores,
        "last_run": state.get("last_run"),
        "wantlist_size": state.get("wantlist_size"),
        "job": j,
    })


@app.post("/api/settings")
def api_settings():
    data = request.get_json(force=True) or {}
    s = load_settings()
    if "username" in data:
        s["username"] = str(data["username"]).strip()
    if data.get("token"):
        s["token"] = str(data["token"]).strip()
    if "interval_hours" in data:
        try:
            s["interval_hours"] = max(0.0, float(data["interval_hours"]))
        except (TypeError, ValueError):
            pass
    if "browser_mode" in data:
        s["browser_mode"] = bool(data["browser_mode"])
    if "ntfy_topic" in data:
        s["ntfy_topic"] = str(data["ntfy_topic"]).strip()
    save_settings(s)
    return jsonify(ok=True)


@app.post("/api/run")
def api_run():
    if not load_settings().get("token"):
        return jsonify(ok=False, error="Add your Discogs token in Settings first."), 400
    body = request.get_json(silent=True) or {}
    return jsonify(ok=start_run(only=body.get("store") or None))


@app.post("/api/stores/toggle")
def api_toggle_store():
    data = request.get_json(force=True) or {}
    s = load_settings()
    off = set(s.get("disabled_stores", []))
    if data.get("enabled"):
        off.discard(data.get("name"))
    else:
        off.add(data.get("name"))
    s["disabled_stores"] = sorted(off)
    save_settings(s)
    return jsonify(ok=True)


if __name__ == "__main__":
    threading.Thread(target=scheduler, daemon=True).start()
    url = f"http://localhost:{PORT}"
    print(f"\n  Vinyl Watch v{VERSION} is running at {url}\n  Map: {url}/map\n  (leave this window open; Ctrl+C to stop)\n")
    def open_browser():
        import shutil, subprocess
        try:
            if shutil.which("termux-open-url"):   # Android (Termux)
                subprocess.run(["termux-open-url", url], check=False)
            else:
                webbrowser.open(url)
        except Exception:
            pass   # just open the address by hand
    threading.Timer(1.5, open_browser).start()
    app.run(host="127.0.0.1", port=PORT, debug=False)
