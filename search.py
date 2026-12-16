"""
Search: a user's matches in the stores of a map area, from the database only.

Area: a centre point with a radius ("near me, within 5 km"), a map rectangle
("search this area"), or both. Results are sorted by distance from the centre,
then match quality (exact pressing, other pressing, title match), then price.
"""

import math

import db
import watcher

EARTH_KM = 6371.0088


def distance_km(lat1, lon1, lat2, lon2):
    """Great-circle (haversine) distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_KM * math.asin(math.sqrt(min(1.0, a)))


def in_bbox(lat, lon, bbox):
    south, west, north, east = bbox
    return south <= lat <= north and west <= lon <= east


def stores_in_area(con, lat=None, lon=None, radius_km=None, bbox=None, store_types=None, map_list=False):
    """Enabled stores with online stock (not type 'none') and a map position inside the area, each with distance_km
    (from the centre: the given point, else the rectangle's middle; None if no
    area given) and when it was last read successfully.
    map_list=True: the list of map pins instead, with the pin-only stores
    (type 'none') and each store's notes."""
    if bbox is not None and (lat is None or lon is None):
        lat, lon = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    out = []
    for s in db.get_stores(con):
        if s["lat"] is None or s["lon"] is None or (s["type"] == "none" and not map_list):
            continue
        if store_types and s["type"] not in store_types:
            continue
        if bbox is not None and not in_bbox(s["lat"], s["lon"], bbox):
            continue
        dist = distance_km(lat, lon, s["lat"], s["lon"]) if lat is not None and lon is not None else None
        if radius_km is not None and dist is not None and dist > radius_km:
            continue
        good = db.last_good_crawl(con, s["id"])
        out.append({"id": s["id"], "slug": s["slug"], "name": s["name"], "type": s["type"],
                    "address": s["address"], "lat": s["lat"], "lon": s["lon"],
                    "url": s["url"] or (f"https://www.discogs.com/seller/{s['seller']}/profile"
                                        if s["seller"] else None),
                    "distance_km": None if dist is None else round(dist, 2),
                    "last_read": good["finished_at"] if good else None})
        if map_list:
            out[-1]["notes"] = s["notes"]
    return out


def search(con, username, lat=None, lon=None, radius_km=None, bbox=None,
           kinds=None, store_types=None, max_price=None, limit=500):
    """Matches for `username` in the area. kinds: subset of {'exact',
    'other_pressing', 'title'}; store_types: subset of {'discogs', 'shopify',
    'woocommerce', 'auto'}; max_price in dollars (unknown prices are kept).
    Returns {"center", "stores", "results"}."""
    if radius_km is not None and (lat is None or lon is None):
        raise ValueError("a radius needs a centre point (lat and lon)")
    if bbox is not None and (lat is None or lon is None):
        lat, lon = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2   # "search this area": its middle
    stores = stores_in_area(con, lat, lon, radius_km, bbox, store_types)
    by_id = {s["id"]: s for s in stores}
    for s in stores:
        s["matches"] = 0
    rows = []
    if by_id:
        marks = ", ".join("?" * len(by_id))
        rows = con.execute(f"""
            SELECT m.kind, m.first_seen, m.release_id,
                   w.artist AS want_artist, w.title AS want_title, w.thumb,
                   i.id AS item_id, i.store_id, i.artist, i.title, i.url, i.price_cents, i.currency,
                   i.condition, i.last_seen
            FROM matches m
            JOIN catalogue_items i ON i.id = m.item_id
            JOIN wantlist w ON w.username = m.username AND w.release_id = m.release_id
            WHERE m.username = ? AND i.in_stock = 1 AND i.store_id IN ({marks})""",
                           (username, *by_id)).fetchall()
    results = []
    for r in rows:
        if kinds and r["kind"] not in kinds:
            continue
        if max_price is not None and r["price_cents"] is not None and r["price_cents"] > max_price * 100:
            continue
        s = by_id[r["store_id"]]
        s["matches"] += 1
        results.append({
            "record": {"release_id": r["release_id"], "artist": r["want_artist"],
                       "title": r["want_title"], "thumb": r["thumb"]},
            "kind": r["kind"], "kind_label": watcher.KIND_LABELS[r["kind"]],
            "listing": {"artist": r["artist"], "title": r["title"], "url": r["url"],
                        "price": watcher.format_price(dict(r)), "price_cents": r["price_cents"],
                        "currency": r["currency"], "condition": r["condition"] or ""},
            "store": {k: s[k] for k in ("slug", "name", "address", "lat", "lon", "distance_km", "last_read")},
            "first_seen": r["first_seen"], "last_seen": r["last_seen"],
        })
    results.sort(key=lambda x: (
        x["store"]["distance_km"] if x["store"]["distance_km"] is not None else 0.0,
        db.KIND_RANK[x["kind"]],
        x["listing"]["price_cents"] is None,
        x["listing"]["price_cents"] or 0,
        x["record"]["artist"], x["record"]["title"]))
    stores.sort(key=lambda s: (s["distance_km"] if s["distance_km"] is not None else 0.0, s["name"]))
    for s in stores:
        del s["id"]
    center = {"lat": lat, "lon": lon} if lat is not None and lon is not None else None
    return {"center": center, "radius_km": radius_km, "stores": stores,
            "results": results[:limit], "total": len(results)}
