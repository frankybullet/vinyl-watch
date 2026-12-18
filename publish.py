"""
Publishing the map as a static site, and the daily routine that feeds it.

The daily run (GitHub Actions, see .github/workflows/crawl.yml):
  copy the wantlists listed in users.yaml from Discogs -> crawl the stores that
  are due -> match from the database -> alert the owner about new matches ->
  write the static site (map page + JSON data) for Cloudflare Pages.

The published site needs no server: web/vwsearch.js does the area search in
the browser, from data/stores.json and data/u/<key>.json, where <key> is each
member's private key (members.py): no file or list names the members.
"""

import json
import os
import shutil
from pathlib import Path

import yaml

import db
import matcher
import push
import search
import watcher
from watcher import log

ROOT = Path(__file__).parent
WEB = ROOT / "web"
USERS_FILE = ROOT / "users.yaml"


def site_users(path=None, extra=()):
    """Discogs usernames to match daily and publish: $DISCOGS_USERNAME, the
    members who joined through the app (extra), and users.yaml (older setup)."""
    path = path or USERS_FILE
    users = []
    if Path(path).exists():
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        users = [str(u).strip() for u in data.get("users") or [] if str(u).strip()]
    for u in extra:
        if u and u.lower() not in {x.lower() for x in users}:
            users.append(u)
    owner = os.environ.get("DISCOGS_USERNAME", "").strip()
    if owner and owner.lower() not in {u.lower() for u in users}:
        users.insert(0, owner)
    return users


def user_keys(users, keys=None):
    """{username: key} for the users whose results get published. keys: from
    members.members(). Without VW_SECRET (a local preview, not the real site)
    a user with no key is published under their username, as before."""
    keys = {u.lower(): k for u, k in (keys or {}).items()}
    out = {}
    for u in users:
        k = keys.get(u.lower())
        if not k and not os.environ.get("VW_SECRET"):
            k = u.lower()
        if k:
            out[u] = k
    return out


def who(u, owner=None):
    """How the public run log names a user: never by their username."""
    owner = owner if owner is not None else os.environ.get("DISCOGS_USERNAME", "")
    return "the owner" if owner and u.lower() == owner.strip().lower() else "a member"


def user_matches(con, username):
    """Every in-stock match of a user, in the shape the map page uses."""
    rows = con.execute("""
        SELECT m.kind, m.first_seen, m.release_id, w.artist AS want_artist, w.title AS want_title, w.thumb,
               s.slug, i.artist, i.title, i.url, i.price_cents, i.currency, i.condition
        FROM matches m
        JOIN catalogue_items i ON i.id = m.item_id
        JOIN stores s ON s.id = i.store_id
        JOIN wantlist w ON w.username = m.username AND w.release_id = m.release_id
        WHERE m.username = ? AND i.in_stock = 1 AND s.enabled = 1
        ORDER BY s.slug, w.artist, w.title""", (username,)).fetchall()
    return [{
        "store": r["slug"], "kind": r["kind"], "kind_label": watcher.KIND_LABELS[r["kind"]],
        "first_seen": r["first_seen"],
        "record": {"release_id": r["release_id"], "artist": r["want_artist"], "title": r["want_title"],
                   "thumb": r["thumb"]},
        "listing": {"artist": r["artist"], "title": r["title"], "url": r["url"],
                    "price": watcher.format_price(dict(r)), "price_cents": r["price_cents"],
                    "currency": r["currency"], "condition": r["condition"] or ""},
    } for r in rows]


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def export_site(con, outdir, users, keys=None):
    """Write the static site into outdir (replacing it). keys: {username: private
    key} (see user_keys); each user's results go to data/u/<key>.json."""
    out = Path(outdir)
    if out.exists():
        shutil.rmtree(out)
    (out / "data" / "u").mkdir(parents=True)
    keys = user_keys(users, keys)
    shutil.copy(WEB / "map.html", out / "index.html")
    for name in ("vwsearch.js", "sw.js", "manifest.webmanifest", "icon.svg", "icon-192.png", "icon-512.png",
                 "apple-touch-icon.png"):
        shutil.copy(WEB / name, out / name)
    # Cloudflare Pages: short cache for the daily data, basic safety headers.
    (out / "_headers").write_text(
        "/*\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: strict-origin-when-cross-origin\n"
        "  Permissions-Policy: geolocation=(self), camera=(), microphone=()\n"
        "/data/*\n  Cache-Control: public, max-age=300\n"
        "/sw.js\n  Cache-Control: no-cache\n", encoding="utf-8")

    stores = search.stores_in_area(con, map_list=True)
    for s in stores:
        del s["id"]
    _write_json(out / "data" / "stores.json", stores)
    published = []
    for u, key in keys.items():
        w = con.execute("SELECT COUNT(*), MAX(synced_at) FROM wantlist WHERE username = ?", (u,)).fetchone()
        if not w[0]:
            continue
        _write_json(out / "data" / "u" / f"{key}.json",
                    {"user": u, "wantlist_size": w[0], "synced_at": w[1], "matches": user_matches(con, u),
                     # for the "other sellers on Discogs" links (wantlists are public on Discogs)
                     "wants": [dict(r) for r in con.execute(
                         "SELECT release_id, artist, title, thumb FROM wantlist WHERE username = ? "
                         "ORDER BY artist, title", (u,))]})
        published.append(u)
    _write_json(out / "data" / "site.json", {
        "version": watcher.VERSION, "generated_at": db.now_iso(), "members_only": True,
        "default_center": {"lat": 45.5225, "lon": -73.5800},
        "push_public_key": push.public_key(), "area_search": True,
        # places already looked through for shops (the app only starts a new
        # store search by itself where none covers the circle)
        "areas": [dict(r) for r in con.execute(
            "SELECT lat, lon, radius_km, created_at FROM areas WHERE shops_found > 0 ORDER BY created_at")]})
    return published


# --------------------------------------------------------------------------
# Alerts for the owner (ntfy / email, as set up for the old checker)
# --------------------------------------------------------------------------

def match_keys(con, username):
    return {(r[0], r[1]) for r in con.execute(
        "SELECT release_id, item_id FROM matches WHERE username = ?", (username,))}


def alert_dicts(con, username, keys):
    """New matches in the format watcher.send_ntfy / send_email expect."""
    out = []
    for rid, iid in sorted(keys):
        r = con.execute("""
            SELECT m.kind, w.artist, w.title, s.name, i.item_key, i.url, i.price_cents, i.currency,
                   i.condition, i.artist AS l_artist, i.title AS l_title
            FROM matches m JOIN catalogue_items i ON i.id = m.item_id JOIN stores s ON s.id = i.store_id
            JOIN wantlist w ON w.username = m.username AND w.release_id = m.release_id
            WHERE m.username = ? AND m.release_id = ? AND m.item_id = ? AND i.in_stock = 1""",
                        (username, rid, iid)).fetchone()
        if not r:
            continue
        listing = f"{r['l_artist']} - {r['l_title']}" if r["l_artist"] else r["l_title"]
        out.append({"store": r["name"], "item_id": r["item_key"], "url": r["url"] or "",
                    "price": watcher.format_price(dict(r)), "condition": r["condition"] or "",
                    "listing_title": listing, "kind": watcher.KIND_LABELS[r["kind"]],
                    "want": {"artist": r["artist"], "title": r["title"], "release_id": rid}})
    return out


def notify(new, errors=()):
    if not new:
        return
    for sender in (watcher.send_ntfy, lambda n: watcher.send_email(n, list(errors))):
        try:
            sender(new)
        except Exception as e:   # an alert failing must not stop publishing
            log(f"  !! Alert failed: {e}")


# --------------------------------------------------------------------------
# The daily routine
# --------------------------------------------------------------------------

def daily(con, settings, site_dir="site", alerts=True, push_file=None):
    """push_file: where to queue each user's new matches for app notifications,
    sent by `vinyl.py push-send` once the updated site is published."""
    import members
    cf = push.Cloudflare()
    ns = members.namespace(cf)
    if ns:
        members.ensure_owner(cf, ns, now=db.now_iso())
    keys = members.members(cf, ns) if ns else {}
    users = site_users(extra=list(keys))
    owner = os.environ.get("DISCOGS_USERNAME", "").strip()
    log(f"{len(users)} member(s).")
    before = {u: match_keys(con, u) for u in users}

    import areas
    area_notes = []
    try:   # "Find record stores here" requests from the app
        area_notes = areas.process_requests(con, settings)
    except Exception as e:
        log(f"  !! Couldn't read the area requests: {e}")
    on = areas.retire_expired(con)
    areas.merge_shared_sellers(con)
    if on:
        log(f"{on} store(s) found by area searches are being watched.")

    for u in users:
        try:
            n = matcher.sync_wantlist(con, u)
            log(f"Wantlist of {who(u, owner)}: {n} records.")
        except Exception as e:   # keep yesterday's copy of that wantlist
            log(f"  !! Could not copy the wantlist of {who(u, owner)} from Discogs: {str(e).replace(u, '…')}")

    import crawler
    # Only the places someone looked at in the app lately (and the places of
    # this run's store searches); every shop if that can't be known.
    places = areas.looked_places()
    if places is not None:
        places += [{"lat": n["lat"], "lon": n["lon"], "radius_km": n["radius_km"]} for n in area_notes]
    statuses = crawler.crawl(con, settings, places=places)
    matcher.match_all(con, settings)

    errors = [k for k, v in statuses.items() if v != "ok"]
    new_by_user = {}
    for u in users:
        new = alert_dicts(con, u, match_keys(con, u) - before.get(u, set()))
        log(f"{len(new)} new match(es) for {who(u, owner)}.")
        if new:
            new_by_user[u] = new
    if owner and alerts:
        notify(new_by_user.get(owner, []), errors)      # ntfy / email, owner only
    for n in area_notes:   # how many of the requester's records the new area has
        known = n.get("user") and n["user"].lower() in {u.lower() for u in users}
        n["in_stock"] = search.search(con, n["user"], n["lat"], n["lon"], n["radius_km"])["total"] if known else None
    if push_file:
        Path(push_file).parent.mkdir(parents=True, exist_ok=True)
        Path(push_file).write_text(json.dumps({"matches": new_by_user, "areas": area_notes}, ensure_ascii=False),
                                   encoding="utf-8")
    published = export_site(con, site_dir, users, keys)
    log(f"Site written to {site_dir}/ for {len(published)} member(s).")
    if errors:
        log(f"Not read this time: {', '.join(errors)}")
    return {"crawled": statuses, "published": published, "new": new_by_user}
