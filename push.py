"""
Notifications from the Vinyl Watch app itself (Web Push), for the published site.

- The page (web/map.html + web/sw.js) asks the phone for permission and sends
  its push subscription to /api/subscribe, a Cloudflare Pages Function
  (functions/api/subscribe.js) that keeps it in a Cloudflare KV store.
- The daily run lists those subscriptions through the Cloudflare API and sends
  each user's new matches with pywebpush, signed with the VAPID key pair
  (public half: push_public_key.txt; private half: the VAPID_PRIVATE_KEY secret).

iPhone: works only from the home-screen app (iOS 16.4+).
Needs: CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID, VAPID_PRIVATE_KEY; and
`pip install -r requirements-push.txt` (only for sending).
"""

import json
import os
import re
from pathlib import Path

import requests

from watcher import log

ROOT = Path(__file__).parent
PUBLIC_KEY_FILE = ROOT / "push_public_key.txt"
CF_API = "https://api.cloudflare.com/client/v4"
NAMESPACE_TITLE = "vinyl-watch-subscriptions"
KV_BINDING = "SUBS"
PROJECT = "vinyl-watch"
PREFIX = "sub:"


def public_key():
    try:
        return PUBLIC_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


class Gone(Exception):
    """The phone unsubscribed (or the app was removed): forget this subscription."""


class Cloudflare:
    def __init__(self, token=None, account=None, session=None):
        self.token = token or os.environ.get("CLOUDFLARE_API_TOKEN", "")
        self.account = account or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
        self.http = session or requests.Session()

    def ok(self):
        return bool(self.token and self.account)

    def call(self, method, path, raw=False, **kw):
        r = self.http.request(method, f"{CF_API}/accounts/{self.account}{path}", timeout=30,
                              headers={"Authorization": f"Bearer {self.token}"}, **kw)
        if raw:
            r.raise_for_status()
            return r.text
        data = r.json() if r.content else {}
        if not r.ok or data.get("success") is False:
            errs = "; ".join(e.get("message", "") for e in data.get("errors", [])) or r.status_code
            raise RuntimeError(f"Cloudflare API: {errs}")
        return data

    def namespace(self, create=True):
        """Id of the KV store holding subscriptions (created on first use)."""
        page = 1
        while True:
            data = self.call("GET", "/storage/kv/namespaces", params={"per_page": 100, "page": page})
            for ns in data.get("result", []):
                if ns.get("title") == NAMESPACE_TITLE:
                    return ns["id"]
            if page >= (data.get("result_info") or {}).get("total_pages", 1):
                break
            page += 1
        if not create:
            return None
        return self.call("POST", "/storage/kv/namespaces", json={"title": NAMESPACE_TITLE})["result"]["id"]

    def subscriptions(self, ns):
        """[(key, {"user", "subscription", "created"})] for every subscribed phone."""
        return self.entries(ns, PREFIX)

    def put(self, ns, key, value, ttl_days=60):
        """Store JSON under key; ttl_days=None keeps it for good."""
        self.call("PUT", f"/storage/kv/namespaces/{ns}/values/{key}",
                  params={"expiration_ttl": int(ttl_days * 86400)} if ttl_days else None,
                  data=json.dumps(value, ensure_ascii=False).encode(), raw=True)

    def entries(self, ns, prefix):
        """[(key, value as JSON)] for the KV keys starting with prefix."""
        out, cursor = [], None
        while True:
            params = {"prefix": prefix, "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            data = self.call("GET", f"/storage/kv/namespaces/{ns}/keys", params=params)
            for k in data.get("result", []):
                try:
                    out.append((k["name"], json.loads(self.call(
                        "GET", f"/storage/kv/namespaces/{ns}/values/{k['name']}", raw=True))))
                except (ValueError, requests.RequestException):
                    continue
            cursor = (data.get("result_info") or {}).get("cursor")
            if not cursor:
                return out

    def delete(self, ns, key):
        self.call("DELETE", f"/storage/kv/namespaces/{ns}/values/{key}")


def write_wrangler_toml(ns_id=None, path=ROOT / "wrangler.toml", repo=None):
    """Pages settings for `wrangler pages deploy`: the site folder, the KV store the
    functions write to (notification subscriptions, area requests) and the GitHub
    repository whose workflow an area request starts."""
    repo = repo if repo is not None else os.environ.get("GITHUB_REPOSITORY", "")
    text = (f'name = "{PROJECT}"\npages_build_output_dir = "site"\n'
            f'compatibility_date = "2025-06-01"\n')
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo or ""):
        text += f'\n[vars]\nGITHUB_REPO = "{repo}"\n'

    if ns_id:
        text += f'\n[[kv_namespaces]]\nbinding = "{KV_BINDING}"\nid = "{ns_id}"\n'
    Path(path).write_text(text, encoding="utf-8")


def setup(cf=None):
    """Before publishing: make sure the KV store exists and bind it to the site.
    Never stops publishing: without it the site just has no notifications."""
    cf = cf or Cloudflare()
    ns = None
    if cf.ok():
        try:
            ns = cf.namespace(create=True)
        except Exception as e:
            log(f"  !! Notifications not set up (the map is still published): {e}")
    write_wrangler_toml(ns)
    log(f"wrangler.toml written ({'with' if ns else 'without'} the notifications store).")
    return ns


# --------------------------------------------------------------------------
# What a notification says
# --------------------------------------------------------------------------

def message(alerts):
    """alerts: new matches of one user (publish.alert_dicts format)."""
    if len(alerts) == 1:
        a = alerts[0]
        w = a["want"]
        body = " · ".join(x for x in (a["store"], a["price"], a["kind"]) if x)
        return {"title": f"In stock: {w['artist']} – {w['title']}", "body": body, "url": "./",
                "tag": "vw-new"}
    lines = [f"{a['want']['artist']} – {a['want']['title']} ({a['store']})" for a in alerts[:3]]
    if len(alerts) > 3:
        lines.append(f"…and {len(alerts) - 3} more")
    return {"title": f"{len(alerts)} wantlist records in stock", "body": "\n".join(lines), "url": "./",
            "tag": "vw-new"}


def webpush_sender(private_key=None, subject=None):
    """A function(subscription, data) that sends one notification."""
    from pywebpush import WebPushException, webpush   # requirements-push.txt
    private_key = private_key or os.environ["VAPID_PRIVATE_KEY"].strip()
    claims = {"sub": subject or os.environ.get("VAPID_SUBJECT") or "https://vinyl-watch.pages.dev"}

    def send(subscription, data):
        try:
            webpush(subscription_info=subscription, data=json.dumps(data), vapid_private_key=private_key,
                    vapid_claims=dict(claims), ttl=24 * 3600, timeout=30)
        except WebPushException as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (404, 410):
                raise Gone() from e
            raise RuntimeError(f"push service answered {code}") from e
    return send


def deliver(cf, ns, new_by_user, sender):
    """Send each user's new matches to their phones. Returns (sent, removed, failed)."""
    sent = removed = failed = 0
    wanted = {u.lower(): msg for u, msg in new_by_user.items()}
    for key, rec in cf.subscriptions(ns):
        data = wanted.get(str(rec.get("user", "")).lower())
        if data is None and "*" in wanted:
            data = wanted["*"]
        if data is None:
            continue
        try:
            sender(rec["subscription"], data)
            sent += 1
        except Gone:
            cf.delete(ns, key)
            removed += 1
        except Exception as e:
            failed += 1
            log(f"  !! A notification wasn't delivered: {e}")
    log(f"Notifications: {sent} sent, {removed} old subscription(s) removed, {failed} failed.")
    return sent, removed, failed


def ready():
    return bool(os.environ.get("VAPID_PRIVATE_KEY") and Cloudflare().ok() and public_key())


def send_pending(path):
    """After publishing: send what the daily run queued in `path`."""
    p = Path(path)
    if not p.exists():
        log("No new matches to notify about.")
        return
    pending = json.loads(p.read_text(encoding="utf-8"))
    matches, area_notes = pending.get("matches", {}), pending.get("areas", [])
    cf = Cloudflare()
    ns = cf.namespace(create=False) if cf.ok() else None
    if not ns:
        log("Notifications aren't set up yet (no Cloudflare store); skipping.")
        return
    sender = webpush_sender() if ready() else None
    if area_notes:
        import areas
        areas.finish_requests(area_notes, cf, ns, sender)
    if not matches:
        log("No new matches to notify about.")
        return
    if sender is None:
        log("Notifications aren't set up (VAPID_PRIVATE_KEY missing); skipping.")
        return
    deliver(cf, ns, {u: message(alerts) for u, alerts in matches.items()}, sender)


def send_test():
    if not ready():
        log("Notifications aren't set up (VAPID_PRIVATE_KEY or Cloudflare secrets missing).")
        return
    cf = Cloudflare()
    ns = cf.namespace(create=False)
    if not ns:
        log("Nobody has turned notifications on yet.")
        return
    deliver(cf, ns, {"*": {"title": "Vinyl Watch test", "body": "Notifications work. 🎶",
                           "url": "./", "tag": "vw-test"}}, webpush_sender())
