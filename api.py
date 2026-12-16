"""
Search API (Flask blueprint), mounted at /api/v2 by app.py.

  GET  /api/v2/search?user=NAME&lat=45.52&lon=-73.58&radius_km=5
  GET  /api/v2/search?user=NAME&bbox=SOUTH,WEST,NORTH,EAST      ("search this area")
       optional: kinds=exact,other_pressing,title  types=discogs,shopify,woocommerce
                 max_price=40  limit=200
  GET  /api/v2/stores                     every store pin, with last read time
  POST /api/v2/wantlist/NAME/sync         copy NAME's wantlist from Discogs, then
                                          match it against the database
  GET  /api/v2/config                     defaults for the map page
  GET  /api/v2/geocode?q=ADDRESS          address -> lat/lon (OpenStreetMap Nominatim,
                                          cached, at most one lookup per second)

Everything reads the database; nothing here contacts a store.
"""

import os
import re
import threading
import time

from flask import Blueprint, current_app, jsonify, request

import db
import matcher
import search as searchmod
import watcher

bp = Blueprint("api_v2", __name__)

USERNAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SYNC_EVERY_S = 600          # a wantlist is copied from Discogs at most every 10 minutes
_last_sync = {}


def get_con():
    return db.connect(current_app.config.get("VINYL_DB"))


def bad(msg, code=400):
    return jsonify(ok=False, error=msg), code


def _float(name):
    v = request.args.get(name)
    if v in (None, ""):
        return None
    try:
        f = float(v)
    except ValueError:
        raise ValueError(f"{name} must be a number")
    if f != f or f in (float("inf"), float("-inf")):
        raise ValueError(f"{name} must be a number")
    return f


def _list(name, allowed):
    v = request.args.get(name)
    if not v:
        return None
    items = {x.strip() for x in v.split(",") if x.strip()}
    unknown = items - allowed
    if unknown:
        raise ValueError(f"unknown {name}: {', '.join(sorted(unknown))}")
    return items


@bp.get("/search")
def api_search():
    user = request.args.get("user", "")
    if not USERNAME.match(user):
        return bad("give a Discogs username: ?user=NAME")
    try:
        lat, lon, radius = _float("lat"), _float("lon"), _float("radius_km")
        max_price = _float("max_price")
        bbox = None
        if request.args.get("bbox"):
            parts = [float(x) for x in request.args["bbox"].split(",")]
            if len(parts) != 4 or parts[0] > parts[2] or parts[1] > parts[3]:
                raise ValueError("bbox must be SOUTH,WEST,NORTH,EAST")
            bbox = tuple(parts)
        if (lat is None) != (lon is None):
            raise ValueError("give both lat and lon")
        if lat is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("lat/lon out of range")
        if radius is not None and not (0 < radius <= 500):
            raise ValueError("radius_km must be between 0 and 500")
        kinds = _list("kinds", set(db.KIND_RANK))
        types = _list("types", {"discogs", "shopify", "woocommerce", "auto"})
        limit = int(request.args.get("limit", 500))
        if not 1 <= limit <= 2000:
            raise ValueError("limit must be between 1 and 2000")
    except ValueError as e:
        return bad(str(e).replace("could not convert string to float", "not a number"))
    con = get_con()
    try:
        if not con.execute("SELECT 1 FROM wantlist WHERE username = ? LIMIT 1", (user,)).fetchone():
            return bad(f"no wantlist for {user} yet: POST /api/v2/wantlist/{user}/sync first", 404)
        out = searchmod.search(con, user, lat, lon, radius, bbox, kinds, types, max_price, limit)
    except ValueError as e:
        return bad(str(e))
    finally:
        con.close()
    return jsonify(ok=True, **out)


@bp.get("/stores")
def api_stores():
    con = get_con()
    try:
        return jsonify(ok=True, stores=searchmod.stores_in_area(con, map_list=True))
    finally:
        con.close()


@bp.get("/wantlist/<user>")
def api_wantlist(user):
    """The wantlist as copied (for the "other sellers on Discogs" links)."""
    if not USERNAME.match(user):
        return bad("not a valid Discogs username")
    con = get_con()
    try:
        rows = con.execute("SELECT release_id, artist, title, thumb FROM wantlist WHERE username = ? "
                           "ORDER BY artist, title", (user,)).fetchall()
        return jsonify(ok=True, wants=[dict(r) for r in rows])
    finally:
        con.close()


@bp.post("/wantlist/<user>/sync")
def api_sync(user):
    if not USERNAME.match(user):
        return bad("not a valid Discogs username")
    now = time.monotonic()
    if now - _last_sync.get(user, -SYNC_EVERY_S) < SYNC_EVERY_S:
        return bad("this wantlist was copied less than 10 minutes ago; try again later", 429)
    _last_sync[user] = now
    con = get_con()
    try:
        n = matcher.sync_wantlist(con, user)
        new = matcher.match_user(con, user)
    except Exception as e:
        msg = str(e)
        if "401" in msg or "403" in msg:
            msg = "Discogs refused: the wantlist may be private."
        elif "404" in msg:
            msg = "Discogs username not found."
        _last_sync.pop(user, None)
        return bad(msg, 502)
    finally:
        con.close()
    return jsonify(ok=True, wantlist_size=n, new_matches=len(new))


@bp.get("/config")
def api_config():
    return jsonify(ok=True, default_user=os.environ.get("DISCOGS_USERNAME", ""),
                   default_center={"lat": 45.5225, "lon": -73.5800})


# Address lookups go through the server so they carry an honest user agent, are
# cached, and respect Nominatim's limit of one request per second.
NOMINATIM = "https://nominatim.openstreetmap.org/search"
_geo_cache = {}
_geo_lock = threading.Lock()
_geo_last = [0.0]


def _nominatim(q):
    with _geo_lock:
        wait = _geo_last[0] + 1.1 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _geo_last[0] = time.monotonic()
        r = watcher.session.get(NOMINATIM, timeout=(5, 15), params={
            "q": q, "format": "json", "limit": 5,          # Montreal first, anywhere allowed
            "viewbox": "-74.1,45.75,-73.3,45.35", "bounded": 0})
    r.raise_for_status()
    return [{"name": x.get("display_name", ""), "lat": float(x["lat"]), "lon": float(x["lon"])}
            for x in r.json()]


@bp.get("/geocode")
def api_geocode():
    q = " ".join(request.args.get("q", "").split())[:200]
    if len(q) < 3:
        return bad("type at least 3 characters")
    key = q.lower()
    if key not in _geo_cache:
        try:
            _geo_cache[key] = _nominatim(q)
        except Exception:
            return bad("address lookup is unavailable right now", 502)
        if len(_geo_cache) > 500:
            _geo_cache.pop(next(iter(_geo_cache)))
    return jsonify(ok=True, places=_geo_cache[key])
