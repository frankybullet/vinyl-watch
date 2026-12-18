"""
Members of this Vinyl Watch, and requests to join (owner's choice, 2026-12-17:
friends join by themselves, the owner approves each one).

Everything lives in the Cloudflare KV store (bound as SUBS for the site's
functions, read here through push.Cloudflare):

  member:<username, lowercase>  {user, token, admin?, joined}
      token: the member's private key. Their results are published at
      data/u/<token>.json (a secret address) and the site's functions accept
      their requests only with it. Nothing lists the members publicly.
  join:<username, lowercase>    {user, note, at, status, claim, notified, token?}
      a request to join, written by functions/api/join.js; status pending /
      approved / declined. `claim` is a secret the asking phone keeps, so only
      that phone collects the key once approved.

The owner ($DISCOGS_USERNAME) is always a member, with admin rights; their
key comes from the VW_SECRET secret (owner_key), so it never has to be stored
anywhere else. VW_SECRET also encrypts the database saved on GitHub.
"""

import hashlib
import hmac
import os

from watcher import log


def owner_key(secret=None):
    """The owner's private key, derived from VW_SECRET ('' without it)."""
    secret = (secret if secret is not None else os.environ.get("VW_SECRET", "")).strip()
    if not secret:
        return ""
    return hmac.new(secret.encode(), b"vinyl-watch owner", hashlib.sha256).hexdigest()[:32]


def namespace(cf):
    if not cf or not cf.ok():
        return None
    try:
        return cf.namespace(create=False)
    except Exception as e:
        log(f"  !! Couldn't open the Cloudflare store: {e}")
        return None


def ensure_owner(cf, ns, owner=None, secret=None, now=None):
    """Make sure the owner's member record exists and carries their key."""
    owner = (owner if owner is not None else os.environ.get("DISCOGS_USERNAME", "")).strip()
    key = owner_key(secret)
    if not (ns and owner and key):
        return None
    k = f"member:{owner.lower()}"
    cur = dict(cf.entries(ns, k)).get(k)
    if not (isinstance(cur, dict) and cur.get("token") == key and cur.get("admin")):
        rec = {"user": owner, "token": key, "admin": True, "joined": (cur or {}).get("joined") or now or ""}
        cf.put(ns, k, rec, ttl_days=None)
    return key


def members(cf=None, ns=None):
    """{username: token} for every member (the owner included, once ensure_owner ran)."""
    import push
    cf = cf or push.Cloudflare()
    ns = ns or namespace(cf)
    if not ns:
        return {}
    out = {}
    for _, rec in cf.entries(ns, "member:"):
        if isinstance(rec, dict) and rec.get("user") and rec.get("token"):
            out[str(rec["user"])] = str(rec["token"])
    return out


def notify_joins(cf=None, sender=None):
    """Tell the owner's phones about new join requests (one notification each).
    Returns how many requests were announced."""
    import push
    cf = cf or push.Cloudflare()
    ns = namespace(cf)
    if not ns:
        log("The Cloudflare store isn't reachable; no join requests to announce.")
        return 0
    owner = os.environ.get("DISCOGS_USERNAME", "").strip().lower()
    pending = [(k, r) for k, r in cf.entries(ns, "join:")
               if isinstance(r, dict) and r.get("status") == "pending" and not r.get("notified")]
    if not pending:
        log("No new join requests.")
        return 0
    subs = [r["subscription"] for _, r in cf.subscriptions(ns)
            if isinstance(r, dict) and str(r.get("user", "")).lower() == owner and r.get("subscription")]
    if not subs:
        log("New join requests, but the owner's phone doesn't have notifications on; they show in Options.")
    if sender is None and subs:
        if not push.ready():
            log("Notifications aren't set up (VAPID_PRIVATE_KEY missing); the requests show in Options.")
            return 0
        sender = push.webpush_sender()
    for key, rec in pending:
        note = (rec.get("note") or "").strip()
        msg = {"title": "Someone asks to join Vinyl Watch",
               "body": f"{rec.get('user')} would like to join" + (f": “{note}”" if note else "") + ". Tap to answer.",
               "url": "./#requests", "tag": f"join-{rec.get('user', '')}"}
        for s in subs:
            try:
                sender(s, msg)
            except Exception as e:
                log(f"  !! Couldn't notify one phone: {e}")
        cf.put(ns, key, {**rec, "notified": True}, ttl_days=60)
    log(f"{len(pending)} join request(s) announced to the owner.")
    return len(pending)
