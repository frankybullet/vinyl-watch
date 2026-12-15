"""
Search API (Flask blueprint), mounted at /api/v2 by app.py.

  GET  /api/v2/search?user=NAME&lat=45.52&lon=-73.58&radius_km=5
  GET  /api/v2/search?user=NAME&bbox=SOUTH,WEST,NORTH,EAST      ("search this area")
       optional: kinds=exact,other_pressing,title  types=discogs,shopify,woocommerce
                 max_price=40  limit=200
  GET  /api/v2/stores                     every store pin, with last read time
  POST /api/v2/wantlist/NAME/sync         copy NAME's wantlist from Discogs, then
                                          match it against the database

Everything reads the database; nothing here contacts a store.
"""

import re
import time

from flask import Blueprint, current_app, jsonify, request

import db
import matcher
import search as searchmod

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
        return jsonify(ok=True, stores=searchmod.stores_in_area(con))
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
