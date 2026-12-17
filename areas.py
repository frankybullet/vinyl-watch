"""
Area search: "Find record stores here" in the app.

Someone asks for a place (centre + radius) from the map page; the request waits
in Cloudflare KV (functions/api/areas.js) and starts the daily workflow, which
calls process_requests():

1. OpenStreetMap (Overpass API) lists the record shops of the area.
2. Each shop's website is looked at once (a few requests, the usual pacing) to
   see whether its stock can be read: a Discogs shop linked from the site, a
   Shopify shop or a WooCommerce shop. The others become map pins only
   (type 'none', "visit in person").
3. The shops go into the store registry (origin 'found') and are crawled by the
   normal schedule, while the area is active (area_active_days after the last
   request); then they are switched off (retire_expired).

Shops are never read because of a search: only once per request (to classify
them) and then by the central daily crawl.
"""

import json
import re
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests

import db
import watcher
from search import distance_km
from watcher import log, norm

# The main Overpass server and two public mirrors: when one is busy, try the next.
OVERPASS_SERVERS = ["https://overpass-api.de/api/interpreter",
                    "https://overpass.kumi.systems/api/interpreter",
                    "https://overpass.private.coffee/api/interpreter"]
OVERPASS_WAITS = (0, 60)   # seconds before each round over the servers; then Nominatim
sleep = time.sleep                   # replaced in tests
MAX_RADIUS_KM = 25
MAX_SHOPS = 150   # nearest shops kept per search (big cities have well over 60 in 25 km)
RECORD_WORDS = r"disqu|vinyl|record|platten|dischi|discos"
DISCOGS_LINK = re.compile(r"discogs\.com/(?:[a-z]{2}/)?(?:seller|user)/([A-Za-z0-9._-]{2,40})", re.I)
CURRENCY = {"CA": "CAD", "US": "USD", "GB": "GBP", "CH": "CHF", "JP": "JPY", "AU": "AUD"}
EURO = {"FR", "BE", "DE", "NL", "LU", "IT", "ES", "PT", "IE", "AT", "FI", "GR", "SK", "SI", "EE",
        "LV", "LT", "MT", "CY", "HR"}
# OpenStreetMap's shop=music also covers instrument shops, sheet music and lessons.
NOT_RECORDS = re.compile(r"guitar|guitare|piano|drum|violin|violon|lutherie|luthier|instrument|partition|sheet music|"
                         r"music school|school of rock|\bschool\b|école de musique|ecole de musique|academy|académie|conservatoire|karaoke|"
                         r"sam ash|guitar center|long & mcquade|long and mcquade|steve's music|"
                         r"\bsax|\bbrass|accordion|accordéon|\bbatterie|\bdj gear", re.I)
IGNORED_WORDS = {"le", "la", "les", "the", "de", "du", "des", "records", "record", "disques", "disquaire",
                 "vinyl", "vinyle", "vinyles", "shop", "store", "music", "musique", "and", "et"}


def now_utc():
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# 1. Record shops of an area, from OpenStreetMap
# --------------------------------------------------------------------------

def overpass_query(lat, lon, radius_km):
    a = f"(around:{int(radius_km * 1000)},{lat:.5f},{lon:.5f})"
    return (f'[out:json][timeout:170];\n(\n'
            f'  nwr["shop"~"^(music|records|vinyl)$"]{a};\n'
            f'  nwr["shop"="second_hand"]["second_hand"~"records|vinyl|music"]{a};\n'
            f'  nwr["shop"~"^(second_hand|books|hifi|collector|antiques|gift|variety_store)$"]'
            f'["name"~"{RECORD_WORDS}",i]{a};\n'
            f');\nout center tags;')


def shops_from_overpass(data, lat, lon, max_shops=MAX_SHOPS):
    """Overpass JSON -> [{name, lat, lon, website, address, city, country}], nearest first."""
    out = []
    for el in data.get("elements", []):
        t = el.get("tags", {})
        name = (t.get("name") or "").strip()
        plat, plon = el.get("lat"), el.get("lon")
        if plat is None and el.get("center"):
            plat, plon = el["center"].get("lat"), el["center"].get("lon")
        if not name or plat is None or plon is None or (NOT_RECORDS.search(name) and not re.search(RECORD_WORDS, name, re.I)):
            continue
        street = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x)
        city = t.get("addr:city") or ""
        place = " ".join(x for x in (t.get("addr:postcode"), city) if x)
        out.append({"name": name, "lat": round(plat, 5), "lon": round(plon, 5),
                    "website": t.get("website") or t.get("contact:website") or t.get("url") or None,
                    "address": ", ".join(x for x in (street, place) if x) or None,
                    "city": city, "country": (t.get("addr:country") or "").upper(),
                    "distance": distance_km(lat, lon, plat, plon)})
    out.sort(key=lambda s: s["distance"])
    kept = []
    for s in out:   # the same shop drawn as a point and as a building
        if not any(norm(s["name"]) == norm(k["name"]) and distance_km(s["lat"], s["lon"], k["lat"], k["lon"]) < 0.2
                   for k in kept):
            kept.append(s)
    return kept[:max_shops]


class MapServersBusy(RuntimeError):
    """Every OpenStreetMap search server was busy: worth trying again later."""


def find_shops(lat, lon, radius_km, max_shops=MAX_SHOPS):
    """One Overpass query (they can take a minute; busy servers answer 429/50x).
    Tries each server, then waits and goes round again."""
    q = overpass_query(lat, lon, radius_km)
    for wait in OVERPASS_WAITS:
        if wait:
            log(f"  All OpenStreetMap search servers are busy; trying again in {wait}s...")
            sleep(wait)
        for url in OVERPASS_SERVERS:
            host = urlparse(url).netloc
            try:
                r = watcher.session.post(url, data={"data": q}, timeout=(10, 180))
                if r.status_code not in (429, 502, 503, 504):
                    r.raise_for_status()
                    data = r.json()
                    # A query that ran out of time still answers 200, with a
                    # "runtime error" remark and an empty or partial list.
                    remark = str(data.get("remark") or "")
                    if "error" in remark.lower() or "timed out" in remark.lower():
                        log(f"  {host} couldn't finish the search ({remark[:80]}).")
                        continue
                    shops = shops_from_overpass(data, lat, lon, max_shops)
                    if not shops:   # "none at all" is rare in a city: double-check before saying so
                        log(f"  {host} found no shops; checking with Nominatim too.")
                        try:
                            shops = shops_from_nominatim(lat, lon, radius_km, max_shops)
                        except Exception:
                            pass
                    return shops
                log(f"  {host} is busy ({r.status_code}).")
            except (requests.Timeout, requests.ConnectionError) as e:
                log(f"  {host} didn't answer ({type(e).__name__}).")
            except ValueError:
                log(f"  {host} sent something unreadable.")
    log("  Trying OpenStreetMap's address search (Nominatim) instead...")
    try:
        return shops_from_nominatim(lat, lon, radius_km, max_shops)
    except Exception as e:
        log(f"  Nominatim didn't work either ({e}).")
    raise MapServersBusy("OpenStreetMap's search servers were busy")


NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"


def _nominatim_box(lat, lon, dlat, dlon):
    """Music shops in one box (at most 40: Nominatim's limit). One request, 1 per second."""
    sleep(1.1)
    r = watcher.session.get(NOMINATIM_SEARCH, timeout=(10, 30), params={
        "q": "music shop", "format": "jsonv2", "bounded": 1, "limit": 40, "extratags": 1, "addressdetails": 1,
        "viewbox": f"{lon - dlon:.5f},{lat + dlat:.5f},{lon + dlon:.5f},{lat - dlat:.5f}"})
    r.raise_for_status()
    return r.json()


def shops_from_nominatim(lat, lon, radius_km, max_shops=MAX_SHOPS):
    """Fallback when Overpass is down: Nominatim's "music shop" search over the
    area's square, and over its four quarters if the square hit the 40 limit."""
    import math
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(lat))))
    found = _nominatim_box(lat, lon, dlat, dlon)
    if len(found) >= 40:
        for sy in (-0.5, 0.5):
            for sx in (-0.5, 0.5):
                found += _nominatim_box(lat + sy * dlat, lon + sx * dlon, dlat / 2, dlon / 2)
    elements = []
    for x in found:
        if x.get("category") != "shop":
            continue
        a, t = x.get("address") or {}, x.get("extratags") or {}
        elements.append({"lat": float(x["lat"]), "lon": float(x["lon"]), "tags": {
            "shop": x.get("type"), "name": x.get("name") or "",
            "website": t.get("website") or t.get("contact:website"),
            "addr:housenumber": a.get("house_number"), "addr:street": a.get("road"),
            "addr:postcode": a.get("postcode"),
            "addr:city": a.get("city") or a.get("town") or a.get("village") or a.get("municipality"),
            "addr:country": (a.get("country_code") or "").upper()}})
    shops = shops_from_overpass({"elements": elements}, lat, lon, max_shops * 3)
    return [s for s in shops if s["distance"] <= radius_km][:max_shops]


# --------------------------------------------------------------------------
# 2. Can its stock be read?
# --------------------------------------------------------------------------

def site_base(url):
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    u = urlparse(url)
    return f"{u.scheme.lower()}://{u.netloc.lower()}"


def probe(url):
    """Look at a shop's website once. Returns {type, url, seller, currency, how}:
    type 'discogs' (a Discogs shop linked from the site, with listings),
    'shopify', 'woocommerce', or 'none' (nothing readable)."""
    out = {"type": "none", "url": url, "seller": None, "currency": None, "how": "no readable online stock"}
    if not url or not re.match(r"^(https?://)?[a-z0-9.-]+\.[a-z]{2,}", url, re.I):
        return out
    if any(h in url.lower() for h in ("facebook.com", "instagram.com", "bandcamp.com")):
        return out
    base = site_base(url)
    html = ""
    try:
        r = watcher.polite_get(base + "/", max_tries=2)
        if r.ok:
            html = r.text[:400_000]
    except Exception:
        pass
    for seller in dict.fromkeys(m.group(1) for m in DISCOGS_LINK.finditer(html)):
        try:
            n = watcher.discogs_get(f"/users/{seller}/inventory",
                                    {"status": "For Sale", "per_page": 1}).get("pagination", {}).get("items", 0)
        except Exception:
            continue
        if n:
            return {**out, "type": "discogs", "seller": seller, "how": f"Discogs shop, {n:,} listings"}
    low = html.lower()
    if "shopify" in low or not html:
        try:
            r = watcher.polite_get(base + "/products.json", params={"limit": 1}, max_tries=2)
            if r.ok and r.json().get("products"):
                cur = None
                try:
                    cur = watcher.polite_get(base + "/cart.js", max_tries=1).json().get("currency")
                except Exception:
                    pass
                return {**out, "type": "shopify", "url": base, "currency": cur, "how": "Shopify shop"}
        except Exception:
            pass
    if "woocommerce" in low or "wp-content" in low:
        try:
            r = watcher.polite_get(base + watcher.WOO_API, params={"per_page": 1}, max_tries=2)
            if r.ok and isinstance(r.json(), list) and r.json():
                return {**out, "type": "woocommerce", "url": base, "how": "WooCommerce shop"}
        except Exception:
            pass
    return out


NOMINATIM_REVERSE = "https://nominatim.openstreetmap.org/reverse"


def area_country(lat, lon):
    """Country of a point, in English (Discogs' 'ships from' names), or None. One request."""
    try:
        r = watcher.session.get(NOMINATIM_REVERSE, timeout=(10, 30), headers={"Accept-Language": "en"},
                                params={"lat": f"{lat:.4f}", "lon": f"{lon:.4f}", "zoom": 3, "format": "jsonv2"})
        name = r.json().get("address", {}).get("country") if r.ok else None
    except Exception:
        return None
    return name    # Discogs' ships_from uses the same English names ("United States", "Canada")


CITY_SHORT = {"new york": "nyc", "brooklyn": "nyc", "los angeles": "la", "san francisco": "sf",
              "london": "london", "chicago": "chicago", "montreal": "mtl", "montréal": "mtl"}


def seller_guesses(name, city):
    words = norm(name).replace("'", "").split()
    core = "".join(w for w in words if w not in IGNORED_WORDS and w != norm(city))
    short = CITY_SHORT.get(norm(city), "")
    out = []
    for g in ("".join(words), core, core + "records", core + norm(city).replace(" ", ""),
              core + short if short else "", "_".join(words), core + ".fr"):
        if len(g) >= 6 and g not in out:
            out.append(g)
    return out[:7]


def guess_discogs_seller(name, city, country):
    """Many shops sell on Discogs without linking it. Try a few usernames made
    from the shop's name; keep one only if it really looks like this shop: at
    least 20 records for sale, shipping from the area's country, and a profile
    location (when given) in that city or country. Precision over recall."""
    if not country:
        return None
    for g in seller_guesses(name, city):
        try:
            u = watcher.discogs_get(f"/users/{g}")
            if (u.get("num_for_sale") or 0) < 20:
                continue
            loc = norm(u.get("location") or "")
            if loc and not ((city and norm(city) in loc) or norm(country) in loc):
                continue
            inv = watcher.discogs_get(f"/users/{g}/inventory", {"status": "For Sale", "per_page": 1})
            listing = (inv.get("listings") or [{}])[0]
            if listing.get("ships_from") != country:
                continue
            return {"seller": u.get("username") or g, "count": u["num_for_sale"]}
        except Exception:
            continue
    return None


def currency_for(country):
    return "EUR" if country in EURO else CURRENCY.get(country)


# --------------------------------------------------------------------------
# 3. Into the registry
# --------------------------------------------------------------------------

def name_words(name):
    return set(norm(name).split()) - IGNORED_WORDS


def same_store(shop, store):
    """Is this OpenStreetMap shop a store we already have?"""
    if store["lat"] is None:
        return False
    d = distance_km(shop["lat"], shop["lon"], store["lat"], store["lon"])
    if shop["website"] and store["url"] and urlparse(site_base(shop["website"])).netloc.removeprefix("www.") == \
            urlparse(site_base(store["url"])).netloc.removeprefix("www.") and d < 2:
        return True
    return d < 0.03 or (d < 0.2 and bool(name_words(shop["name"]) & name_words(store["name"])))


def unique_slug(con, shop):
    base = db.slugify(shop["name"]) or "store"
    for cand in (base, f"{base}-{db.slugify(shop['city'])}" if shop["city"] else None,
                 *(f"{base}-{i}" for i in range(2, 100))):
        if cand and not db.get_store(con, cand):
            return cand
    return f"{base}-{secrets.token_hex(3)}"


def discover(con, lat, lon, radius_km, settings=None, area_id=None, label=None, requested_by=None, now=None,
             max_shops=MAX_SHOPS):
    """Find the record shops around (lat, lon) and add the new ones. Returns a summary."""
    settings = settings or {}
    radius_km = max(0.3, min(float(radius_km), MAX_RADIUS_KM))
    now = now or now_utc()
    area_id = area_id or secrets.token_hex(8)
    shops = find_shops(lat, lon, radius_km, max_shops=max_shops) if max_shops != MAX_SHOPS else \
        find_shops(lat, lon, radius_km)
    log(f"OpenStreetMap lists {len(shops)} record shop(s) within {radius_km:g} km.")
    known = db.get_stores(con, enabled_only=False)
    cities = Counter(s["city"] for s in shops if s["city"])
    main_city = cities.most_common(1)[0][0] if cities else ""
    country = area_country(lat, lon) if shops else None
    new, readable = [], 0
    for shop in shops:
        same = next((s for s in known if same_store(shop, s)), None)
        if same and same["type"] == "none" and same["origin"] == "found":
            # A pin from an earlier search: the name guesses may have improved
            # since. Discogs only; the shop's own website isn't asked again.
            g = guess_discogs_seller(shop["name"], shop["city"] or main_city, country)
            if g:
                db.upsert_store(con, same["slug"], type="discogs", seller=g["seller"], enabled=True,
                                notes=f"Found on OpenStreetMap (Discogs shop {g['seller']}, {g['count']:,} listings).")
                same = dict(db.get_store(con, same["slug"]))
                log(f"  ~ {shop['name']}: now readable, Discogs shop {g['seller']}, {g['count']:,} listings")
        if same:
            readable += same["type"] != "none"
            continue
        p = probe(shop["website"])
        if p["type"] == "none":
            g = guess_discogs_seller(shop["name"], shop["city"] or main_city, country)
            if g:
                p = {**p, "type": "discogs", "seller": g["seller"],
                     "how": f"Discogs shop {g['seller']}, {g['count']:,} listings"}
        slug = unique_slug(con, shop)
        db.upsert_store(con, slug, name=shop["name"][:100], type=p["type"], url=p["url"] or shop["website"],
                        seller=p["seller"], address=shop["address"], lat=shop["lat"], lon=shop["lon"],
                        currency=p["currency"] or currency_for(shop["country"]), origin="found",
                        area_id=area_id, enabled=True,
                        crawl_every_hours=float(settings.get("crawl_every_hours", 24)),
                        notes=f"Found on OpenStreetMap ({p['how']}).")
        known.append(dict(db.get_store(con, slug)))
        readable += p["type"] != "none"
        new.append(slug)
        log(f"  + {shop['name']}: {p['how']}")
    # Name it after the city most of its shops are in (the map's middle can be
    # across a river: Weehawken for New York); else the app's label.
    label = main_city or label or f"{lat:.3f}, {lon:.3f}"
    until = (now + timedelta(days=float(settings.get("area_active_days", 30)))).isoformat(timespec="seconds")
    with con:
        con.execute("INSERT OR REPLACE INTO areas (id, label, lat, lon, radius_km, requested_by, created_at, "
                    "active_until, shops_found, shops_readable) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (area_id, label, lat, lon, radius_km, requested_by, now.isoformat(timespec="seconds"),
                     until, len(shops), readable))
    retire_expired(con, now)
    merge_shared_sellers(con)
    return {"id": area_id, "label": label, "lat": lat, "lon": lon, "radius_km": radius_km,
            "found": len(shops), "readable": readable, "new": new}


def retire_expired(con, now=None):
    """Stores found by area searches stay on (crawled, searched, on the map) while
    an active area covers them, and are switched off after. Returns how many are on."""
    now = (now or now_utc()).isoformat(timespec="seconds")
    active = con.execute("SELECT lat, lon, radius_km FROM areas WHERE active_until > ?", (now,)).fetchall()
    on = 0
    with con:
        for s in con.execute("SELECT id, lat, lon, enabled FROM stores WHERE origin = 'found'").fetchall():
            keep = any(distance_km(a["lat"], a["lon"], s["lat"], s["lon"]) <= a["radius_km"] + 0.1 for a in active)
            on += keep
            if bool(s["enabled"]) != keep:
                con.execute("UPDATE stores SET enabled = ? WHERE id = ?", (int(keep), s["id"]))
    return on


def looked_places(cf=None):
    """Where the app was used in the last few days (functions/api/looks.js):
    [{lat, lon, radius_km}], one per user and ~10 km cell. None when the KV
    store can't be read (then the daily run reads every shop, as before)."""
    import push
    try:
        cf = cf or push.Cloudflare()
        if not cf.ok():
            return None
        ns = cf.namespace(create=False)
        if not ns:
            return None
        return [{"lat": float(v["lat"]), "lon": float(v["lon"]), "radius_km": float(v["radius_km"])}
                for _, v in cf.entries(ns, "look:") if isinstance(v, dict) and "lat" in v]
    except Exception as e:
        log(f"  !! Couldn't read where the app was used ({e}); reading every shop.")
        return None


def in_places(store, places, margin_km=2.0, min_km=5.0):
    """Is this store inside one of the looked-at circles (a little wider)?"""
    if store["lat"] is None or store["lon"] is None:
        return False
    return any(distance_km(p["lat"], p["lon"], store["lat"], store["lon"]) <= max(p["radius_km"] + margin_km, min_km)
               for p in places)


def merge_shared_sellers(con):
    """Two shops can share one Discogs inventory (e.g. a shop and its annex).
    Read it once: the first store keeps it; a found store that repeats it
    becomes a map pin only, and its copy of the stock is dropped.
    Returns the slugs changed."""
    owner, changed = {}, []
    rows = con.execute("SELECT id, slug, name, seller, origin FROM stores WHERE type = 'discogs' AND enabled = 1 "
                       "AND seller IS NOT NULL ORDER BY origin = 'found', id").fetchall()
    with con:
        for r in rows:
            key = r["seller"].strip().lower()
            if key not in owner:
                owner[key] = r
                continue
            if r["origin"] != "found":   # hand-listed stores are never changed here
                continue
            first = owner[key]
            con.execute("UPDATE stores SET type = 'none', notes = ? WHERE id = ?",
                        (f"Same Discogs shop as {first['name']} ({r['seller']}): its records are listed there.",
                         r["id"]))
            con.execute("UPDATE catalogue_items SET in_stock = 0 WHERE store_id = ?", (r["id"],))
            con.execute("DELETE FROM matches WHERE item_id IN (SELECT id FROM catalogue_items WHERE store_id = ?)",
                        (r["id"],))
            changed.append(r["slug"])
            log(f"  {r['name']}: same Discogs shop as {first['name']}; read once, under {first['name']}.")
    return changed


# --------------------------------------------------------------------------
# Requests from the app (Cloudflare KV, written by functions/api/areas.js)
# --------------------------------------------------------------------------

def process_requests(con, settings, cf=None, now=None):
    """Handle the queued "Find record stores here" requests. Returns notes for
    after publishing (finish_requests): one per request."""
    import push
    cf = cf or push.Cloudflare()
    if not cf.ok():
        return []
    ns = cf.namespace(create=False)
    if not ns:
        return []
    notes = []
    for key, rec in cf.entries(ns, "area:"):
        if rec.get("status") != "queued":
            continue
        try:
            lat, lon, radius = float(rec["lat"]), float(rec["lon"]), float(rec["radius_km"])
            log(f"Area search requested: {rec.get('label') or f'{lat:.3f}, {lon:.3f}'} ({radius:g} km)")
            cf.put(ns, key, {**rec, "status": "searching"})
            res = discover(con, lat, lon, radius, settings, area_id=rec.get("id"),
                           label=rec.get("label") or None, requested_by=rec.get("user"), now=now)
            rec = {**rec, "status": "reading", "result": {k: res[k] for k in ("label", "found", "readable")}}
            cf.put(ns, key, rec)
            notes.append({"key": key, "record": rec, "user": rec.get("user"), **res})
        except MapServersBusy as e:
            tries = int(rec.get("tries", 0)) + 1
            if tries < 3:   # keep it for the next run rather than give up
                log(f"  !! {e}; the request will be tried again at the next run.")
                cf.put(ns, key, {**rec, "status": "queued", "tries": tries,
                                 "error": "OpenStreetMap was busy; trying again at the next update"})
            else:
                cf.put(ns, key, {**rec, "status": "failed", "error": f"{e} (3 tries)"})
        except Exception as e:
            log(f"  !! Area search failed: {e}")
            cf.put(ns, key, {**rec, "status": "failed", "error": str(e)[:200]})
    return notes


def finish_requests(notes, cf, ns, sender=None):
    """After publishing: mark the requests done and tell the person who asked."""
    import push
    for n in notes:
        cf.put(ns, n["key"], {**n["record"], "status": "done",
                              "result": {k: n.get(k) for k in ("label", "found", "readable", "in_stock")}})
    if sender is None:
        return
    for n in notes:
        if not n.get("user"):
            continue
        body = (f"{n['readable']} with stock we can read"
                + (f" · {n['in_stock']} of your wantlist records in stock" if n.get("in_stock") is not None else "")
                + ". Tap to see them.")
        msg = {"title": f"{n['label']}: {n['found']} record store{'s' if n['found'] != 1 else ''} found",
               "body": body, "tag": f"vw-area-{n['id']}",
               "url": f"./#@{n['lat']:.5f},{n['lon']:.5f},{n['radius_km']:g}"}
        push.deliver(cf, ns, {n["user"]: msg}, sender)
