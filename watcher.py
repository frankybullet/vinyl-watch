#!/usr/bin/env python3
"""
Vinyl Watch - alerts you when a record from your Discogs wantlist
shows up in stock at a Montreal record store.

Environment variables (set as GitHub Actions secrets):
  DISCOGS_USERNAME   your Discogs username
  DISCOGS_TOKEN      personal access token (discogs.com/settings/developers)
  NTFY_TOPIC         (optional) ntfy.sh topic name for phone push alerts
  SMTP_USER          (optional) sending email address, e.g. you@gmail.com
  SMTP_PASSWORD      (optional) app password for that address
  EMAIL_TO           (optional) where to send alerts (defaults to SMTP_USER)
  SMTP_HOST          (optional) default smtp.gmail.com
  SMTP_PORT          (optional) default 465
"""

import html as htmllib
import json
import os
import re
import smtplib
import sys
import time
import unicodedata
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "state.json"
CONFIG_FILE = ROOT / "stores.yaml"
USER_AGENT = "VinylWatchMontreal/1.0 +https://github.com"

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


def log(msg):
    print(msg, flush=True)


# --------------------------------------------------------------------------
# Text matching helpers
# --------------------------------------------------------------------------

def norm(s):
    """Lowercase, strip accents and punctuation, collapse spaces."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s.startswith("the "):
        s = s[4:]
    return s


def clean_discogs_artist(name):
    """'Prince (2)' -> 'Prince', 'Artist*' -> 'Artist'."""
    name = re.sub(r"\s*\(\d+\)$", "", name or "").strip()
    return name.rstrip("*").strip()


NON_VINYL = re.compile(r"\b(cd|cds|compact disc|cassette|cass|k7|tape|dvd|blu ray|t shirt|tshirt|shirt|poster|book|livre)\b")
VINYL = re.compile(r"\b(vinyl|vinyle|lp|lps|2lp|3lp|12|7|10|45 tours|33 tours|ep)\b")


def is_vinyl_text(text):
    t = norm(text)
    if VINYL.search(t):
        return True
    if NON_VINYL.search(t):
        return False
    return True  # unknown -> don't exclude


# Words that may appear next to a title without making it a different album.
FILLER = set("""vinyl vinyle lp lps 2lp 3lp cd cds ep single 7 10 12 inch pouces 33 45 tours rpm
180g 140g 150g 200g gram gatefold new neuf used usage usagee usage nm vg ex mint sealed
reissue re issue remaster remastered remasterise deluxe limited limitee edition edtion expanded anniversary
special version mono stereo import imports color colour coloured colored clear black white red blue green
yellow pink orange purple grey gray gold silver translucent splatter marble picture disc disque
original orig pressing press repress vinyles and by of the a de la le les du des et ft feat
box set bundle bonus""".split())


# "2xlp", "3lp", "2xcd", "2x12" etc: format counts are edition words too.
FORMAT_COUNT = re.compile(r"^\d+x?(lp|lps|cd|cds|12|10|7|cassette|k7)?$|^x\d+$")


# Listings with these words are a different release unless the wanted title has them too.
OTHER_VERSION = {"instrumental", "instrumentals", "karaoke", "tribute", "acapella", "remixes", "remixed"}


SEQUEL_WORDS = {"pt", "part", "vol", "volume", "ii", "iii", "iv", "again"}


def _strip_phrase(text, phrase):
    return re.sub(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", " ", text)


def text_match(want, haystack):
    """True if the want's artist and title both appear in haystack, and the
    haystack isn't really a different album by the same artist."""
    hay = " " + norm(haystack) + " "
    title = want["title_n"]
    if not title or f" {title} " not in hay:
        return False
    if want["various"]:
        return len(title) >= 6  # compilations: require a reasonably specific title
    if not any(f" {a} " in hay for a in want["artists_n"] if a):
        return False
    other = (set(hay.split()) & OTHER_VERSION) - set(title.split())
    if other:
        return False
    # "Title Pt II", "Title Vol 2", "Title Again": a sequel, not the wanted album.
    after = hay.split(f" {title} ", 1)[1].split()
    if after and after[0] in SEQUEL_WORDS and after[0] not in title.split():
        return False
    # Short or self-titled albums ("Gorillaz" by Gorillaz, "Blue") match far too
    # easily, so there the rest of the listing must be just edition/format words.
    self_titled = title in want["artists_n"]
    if self_titled or len(title.split()) <= 1:
        rest = hay
        for a in sorted(set(want["artists_n"]), key=len, reverse=True):
            if a:
                rest = _strip_phrase(rest, a)
        if not self_titled:
            rest = _strip_phrase(rest, title)
        leftovers = [t for t in rest.split()
                     if t not in FILLER and not t.isdigit() and not FORMAT_COUNT.match(t)]
        if leftovers:
            return False
    return True


# --------------------------------------------------------------------------
# Polite HTTP: pace requests per website, back off when told to slow down
# --------------------------------------------------------------------------

from urllib.parse import urlparse

SLOW_DOWN = {420, 429, 430}   # "too many requests" codes used by Discogs/Shopify/CDNs


class SlowDownError(Exception):
    pass


# Shopify's bot filter turns away requests that don't look like they come from a
# web browser. When this is on, store websites (never Discogs) are sent the same
# headers a regular browser sends. Pacing and limits stay exactly the same.
BROWSER_MODE = os.environ.get("BROWSER_MODE", "").lower() in ("1", "true", "yes")
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"),
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-CA,fr;q=0.9,en-CA;q=0.8,en;q=0.7",
}

MIN_GAP = {"api.discogs.com": 1.5}   # seconds between requests to the same site
DEFAULT_GAP = 4.0
_last_request = {}


def _pace(host):
    gap = MIN_GAP.get(host, DEFAULT_GAP)
    wait = _last_request.get(host, 0) + gap - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request[host] = time.monotonic()


def polite_get(url, params=None, headers=None, label=None, max_tries=5):
    """GET with per-site pacing. Waits and retries on 'too many requests' and
    server errors; returns the final response (caller checks the status)."""
    host = urlparse(url).netloc
    label = label or host
    r = None
    for attempt in range(max_tries):
        _pace(host)
        h = dict(headers or {})
        if BROWSER_MODE and host != "api.discogs.com":
            h = {**BROWSER_HEADERS, **h}
        try:
            r = session.get(url, params=params, headers=h, timeout=(10, 30))
        except requests.RequestException as e:
            if attempt == max_tries - 1:
                raise
            wait = 10 * (attempt + 1)
            log(f"  {label}: connection problem ({type(e).__name__}), retrying in {wait}s...")
            time.sleep(wait)
            continue
        if r.status_code in SLOW_DOWN or r.status_code >= 500:
            if attempt == max_tries - 1:
                if r.status_code in SLOW_DOWN:
                    raise SlowDownError(f"{label} kept asking us to slow down")
                return r
            try:
                wait = float(r.headers.get("Retry-After", ""))
            except ValueError:
                wait = min(15 * 2 ** attempt, 180)   # 15, 30, 60, 120, 180...
            wait = max(5.0, min(wait, 300.0))
            # Slow down for the rest of this run too.
            MIN_GAP[host] = min(MIN_GAP.get(host, DEFAULT_GAP) * 1.5, 10.0)
            what = "asked us to slow down" if r.status_code in SLOW_DOWN else "had a server error"
            log(f"  {label} {what} ({r.status_code}). Waiting {int(wait)}s, then retrying "
                f"(attempt {attempt + 2}/{max_tries})...")
            time.sleep(wait)
            continue
        return r
    return r


# --------------------------------------------------------------------------
# Discogs
# --------------------------------------------------------------------------

def discogs_get(path, params=None):
    token = os.environ["DISCOGS_TOKEN"]
    r = polite_get("https://api.discogs.com" + path, params=params, label="Discogs",
                   headers={"Authorization": f"Discogs token={token}"})
    r.raise_for_status()
    # Discogs allows 60 requests/minute; ease off when close to the limit.
    try:
        remaining = int(r.headers.get("X-Discogs-Ratelimit-Remaining", "60"))
    except ValueError:
        remaining = 60
    if remaining < 5:
        log("  Close to the Discogs limit, pausing 30s...")
        time.sleep(30)
    return r.json()


def load_wantlist(username):
    wants = []
    page = 1
    while True:
        data = discogs_get(f"/users/{username}/wants", {"per_page": 100, "page": page})
        for w in data.get("wants", []):
            bi = w.get("basic_information", {})
            artists = [clean_discogs_artist(a.get("name", "")) for a in bi.get("artists", [])]
            formats = " ".join(f.get("name", "") for f in bi.get("formats", []))
            artists_n = [norm(a) for a in artists]
            wants.append({
                "release_id": bi.get("id") or w.get("id"),
                "master_id": bi.get("master_id"),
                "artist": ", ".join(artists),
                "title": bi.get("title", ""),
                "title_n": norm(bi.get("title", "")),
                "artists_n": artists_n,
                "various": any(a in ("various", "various artists") for a in artists_n),
                "vinyl": "vinyl" in formats.lower(),
                "thumb": bi.get("thumb", ""),
            })
        pages = data.get("pagination", {}).get("pages", 1)
        if page >= pages:
            break
        page += 1
    return wants


DISCOGS_PAGE_CAP = 100   # Discogs won't page past 100 x 100 listings of someone else's shop


def check_discogs_seller(store, wants, settings):
    """Reads a seller's listings. Discogs only lets outsiders see 10,000 listings
    per sort order, so big shops are read newest-first and then oldest-first."""
    by_release = {}
    for w in wants:
        by_release.setdefault(w["release_id"], []).append(w)
    matches, seen = [], set()
    max_pages = min(int(settings.get("discogs_max_pages", 150)), DISCOGS_PAGE_CAP)

    def handle(item):
        if item.get("id") in seen:
            return
        seen.add(item.get("id"))
        rel = item.get("release", {})
        price = item.get("price", {})
        base = {
            "store": store["name"],
            "item_id": f"listing-{item.get('id')}",
            "url": item.get("uri"),
            "price": f"{price.get('value', '?')} {price.get('currency', '')}".strip(),
            "condition": item.get("condition", ""),
            "listing_title": rel.get("description", ""),
        }
        exact = by_release.get(rel.get("id"))
        if exact:
            for w in exact:
                matches.append({**base, "want": w, "kind": "Exact pressing"})
        elif settings.get("match_other_pressings", True):
            hay = f"{rel.get('artist', '')} {rel.get('title', '')}"
            fmt = rel.get("format", "") or rel.get("description", "")
            for w in wants:
                if w["vinyl"] and not is_vinyl_text(fmt):
                    continue
                if text_match(w, hay):
                    matches.append({**base, "want": w, "kind": "Other pressing"})

    def read(order_by, pages_wanted):
        """Returns the inventory size reported by Discogs."""
        sort, order = order_by
        total, page = 0, 1
        while page <= pages_wanted:
            try:
                data = discogs_get(
                    f"/users/{store['seller']}/inventory",
                    {"status": "For Sale", "sort": sort, "sort_order": order,
                     "per_page": 100, "page": page})
            except requests.HTTPError as e:
                code = e.response.status_code if e.response is not None else None
                if code == 403 and page > 1:
                    log(f"  Discogs stopped at page {page} ({order}); keeping what was read.")
                    break
                raise
            pag = data.get("pagination", {})
            total = pag.get("items", total)
            for item in data.get("listings", []):
                handle(item)
            if page >= pag.get("pages", 1):
                break
            page += 1
        return total

    total = read(("listed", "desc"), max_pages)
    reachable = max_pages * 100
    if total > reachable:
        log(f"  {total:,} listings; Discogs shows 10,000 at a time, so reading the shop "
            f"in several different orders to reach the rest...")
        for sort, order in (("listed", "asc"), ("price", "asc"), ("price", "desc"),
                            ("artist", "asc"), ("artist", "desc"), ("item", "asc"), ("item", "desc")):
            if len(seen) >= total * 0.99:
                break
            before = len(seen)
            read((sort, order), max_pages)
            log(f"  Order {sort}/{order}: {len(seen) - before:,} new listings ({len(seen):,} of {total:,}).")
        if len(seen) < total * 0.9:
            log(f"  Note: {total - len(seen):,} listings of this shop could not be reached through Discogs.")
    log(f"  Read {len(seen):,} listings.")
    return matches


# --------------------------------------------------------------------------
# Shopify
# --------------------------------------------------------------------------

def shopify_products(base_url, collection, max_pages):
    base_url = base_url.rstrip("/")
    path = f"/collections/{collection}/products.json" if collection else "/products.json"
    for page in range(1, max_pages + 1):
        r = polite_get(base_url + path, params={"limit": 250, "page": page},
                       max_tries=1 if page == 1 else 3)
        r.raise_for_status()
        products = r.json().get("products", [])
        if not products:
            return
        yield from products
        if len(products) < 250:
            return


def check_shopify(store, wants, settings):
    try:
        return check_shopify_feed(store, wants, settings)
    except (SlowDownError, requests.HTTPError) as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(e, requests.HTTPError) and code not in (403, 404, 429):
            raise
        log(f"  Product feed refused ({code or 'too many requests'}); trying the store's sitemap instead...")
        return check_shopify_sitemap(store, wants, settings)


def check_shopify_feed(store, wants, settings):
    if BROWSER_MODE:
        try:
            polite_get(store["url"].rstrip("/") + "/", max_tries=1)
        except Exception:
            pass
    matches = []
    collections = store.get("collections") or [None]
    seen = set()
    for coll in collections:
        for p in shopify_products(store["url"], coll, settings.get("shopify_max_pages", 60)):
            if p["id"] in seen:
                continue
            seen.add(p["id"])
            available = [v for v in p.get("variants", []) if v.get("available")]
            if not available:
                continue
            tags = p.get("tags", [])
            tags = " ".join(tags) if isinstance(tags, list) else str(tags)
            hay = f"{p.get('title', '')} {p.get('vendor', '')}"
            media_text = f"{p.get('title', '')} {p.get('product_type', '')} {tags} " + \
                         " ".join(v.get("title", "") for v in available)
            for w in wants:
                if w["vinyl"] and not is_vinyl_text(media_text):
                    continue
                if text_match(w, hay):
                    matches.append({
                        "store": store["name"],
                        "item_id": f"product-{p['id']}",
                        "url": f"{store['url'].rstrip('/')}/products/{p.get('handle')}",
                        "price": f"{available[0].get('price', '?')} $",
                        "condition": "",
                        "listing_title": f"{p.get('vendor', '')} - {p.get('title', '')}".strip(" -"),
                        "want": w,
                        "kind": "Title match (check pressing)",
                    })
    return matches


SITEMAP_CACHE = {}   # store name -> {handle: [wantlist release ids already ruled out]}


def check_shopify_sitemap(store, wants, settings):
    """Fallback: read the product sitemap (usually watched less closely), find
    products whose title matches a wantlist record, then confirm only those."""
    base = store["url"].rstrip("/")
    root = polite_get(base + "/sitemap.xml", max_tries=2)
    root.raise_for_status()
    children = [u for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", root.text)
                if "sitemap_products" in u]
    if not children:
        raise RuntimeError("no product sitemap found")
    products = {}
    for child in children:
        r = polite_get(htmllib.unescape(child), max_tries=2)
        r.raise_for_status()
        for block in re.findall(r"<url>(.*?)</url>", r.text, flags=re.S):
            loc = re.search(r"<loc>\s*([^<]+?)\s*</loc>", block)
            if not loc or "/products/" not in loc.group(1):
                continue
            handle = loc.group(1).rstrip("/").rsplit("/products/", 1)[1]
            titles = [htmllib.unescape(t) for t in re.findall(r"<image:title>(.*?)</image:title>", block, flags=re.S)]
            products[handle] = " ".join(titles) or handle.replace("-", " ")
    log(f"  Sitemap lists {len(products):,} products.")

    # Candidates: a wanted title appears in the product title (artist is often
    # only in the product's "vendor" field, so it's checked after confirming).
    cands = {}
    for handle, text in products.items():
        hay = " " + norm(text + " " + handle.replace("-", " ")) + " "
        for w in wants:
            if w["title_n"] and len(w["title_n"]) >= 4 and f" {w['title_n']} " in hay:
                cands.setdefault(handle, []).append(w)
    # Skip what an earlier check already ruled out (wrong artist or not vinyl).
    ruled_out = SITEMAP_CACHE.setdefault(store["name"], {})
    for handle in list(cands):
        todo = [w for w in cands[handle] if w["release_id"] not in ruled_out.get(handle, [])]
        if todo:
            cands[handle] = todo
        else:
            del cands[handle]

    cap = int(settings.get("sitemap_confirm_cap", 100))
    if len(cands) > cap:
        log(f"  {len(cands)} possible matches to confirm; doing the {cap} most likely now "
            f"and the rest on the next checks.")
        def has_artist(item):
            h, ws = item
            hay = " " + norm(products[h] + " " + h.replace("-", " ")) + " "
            return not any(a and f" {a} " in hay for w in ws for a in w["artists_n"])
        cands = dict(sorted(cands.items(), key=has_artist)[:cap])
    else:
        log(f"  {len(cands)} possible matches to confirm.")

    def rule_out(handle, ws):
        ruled_out.setdefault(handle, [])
        ruled_out[handle] += [w["release_id"] for w in ws if w["release_id"] not in ruled_out[handle]]

    matches = []
    confirmed = 0
    for n_done, (handle, ws) in enumerate(cands.items(), 1):
        if n_done % 10 == 0:
            log(f"  Confirmed {n_done}/{len(cands)}...")
        try:
            r = polite_get(f"{base}/products/{handle}.js", max_tries=2)
        except SlowDownError:
            log("  The store is refusing product pages; finishing with its search box instead...")
            try:
                return matches + check_shopify_search(store, wants, settings)
            except SlowDownError:
                log("  The search box is refusing too; keeping what was found.")
                break
        if not r.ok:
            continue
        confirmed += 1
        p = r.json()
        if not p.get("available"):
            continue   # may be restocked later, so don't rule it out
        media_text = f"{p.get('title', '')} {p.get('type', '')} {' '.join(p.get('tags', []))}"
        hay = f"{p.get('title', '')} {p.get('vendor', '')}"
        try:
            price = f"{int(p['price']) / 100:.2f} $"
        except (KeyError, TypeError, ValueError):
            price = "?"
        for w in ws:
            if w["vinyl"] and not is_vinyl_text(media_text):
                rule_out(handle, [w])
                continue
            if not text_match(w, hay):
                rule_out(handle, [w])
                continue
            if True:
                matches.append({
                    "store": store["name"], "item_id": f"product-{p.get('id', handle)}",
                    "url": f"{base}/products/{handle}", "price": price, "condition": "",
                    "listing_title": f"{p.get('vendor', '')} - {p.get('title', '')}".strip(" -"),
                    "want": w, "kind": "Title match (check pressing)",
                })
    return matches


def check_shopify_search(store, wants, settings):
    """Third way in: the store's own search-box suggestions, one request per
    wantlist record. Far fewer requests than confirming hundreds of products."""
    base = store["url"].rstrip("/")
    matches, seen = [], set()
    # Some stores redirect to a language path (e.g. /fr-ca) and the redirect scrambles
    # search requests, so find that path first and use it directly.
    prefix = ""
    try:
        home = polite_get(base + "/", max_tries=1)
        path = urlparse(getattr(home, "url", base) or base).path.rstrip("/")
        if re.fullmatch(r"/[a-z]{2}(-[a-z]{2,4})?", path, flags=re.I):
            prefix = path
            log(f"  Using the store's language path {prefix}.")
    except Exception:
        pass
    search_url = base + prefix + "/search/suggest.json"
    refused = 0
    for i, w in enumerate(wants, 1):
        if i % 20 == 0:
            log(f"  Searched {i}/{len(wants)}...")
        if w["various"]:
            q = w["title"]
        elif w["title_n"] in w["artists_n"]:
            q = w["artist"].split(",")[0]
        else:
            q = f"{w['artist'].split(',')[0]} {w['title']}"
        q = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", q)   # invisible characters
        q = " ".join(q.split()[:8])                            # long titles confuse search
        try:
            r = polite_get(search_url, max_tries=2,
                           params={"q": q, "resources[type]": "product", "resources[limit]": 10})
        except SlowDownError:
            if not seen and not matches and i <= 3:
                raise
            log("  The store asked us to slow down; stopping here and keeping what was found.")
            break
        if r.status_code == 422:      # this one query was refused; try the next record
            refused += 1
            if refused >= 5 and not matches:
                raise RuntimeError("the store's search refused every request")
            continue
        refused = 0
        r.raise_for_status()
        try:
            prods = r.json()["resources"]["results"]["products"]
        except (KeyError, ValueError, TypeError):
            raise RuntimeError("the store's search didn't answer in the expected way")
        for p in prods:
            if not p.get("available") or p.get("id") in seen:
                continue
            tags = p.get("tags", [])
            tags = " ".join(tags) if isinstance(tags, list) else str(tags)
            media_text = f"{p.get('title', '')} {p.get('type', '')} {tags}"
            if w["vinyl"] and not is_vinyl_text(media_text):
                continue
            if text_match(w, f"{p.get('title', '')} {p.get('vendor', '')}"):
                seen.add(p.get("id"))
                matches.append({
                    "store": store["name"], "item_id": f"product-{p.get('id')}",
                    "url": f"{base}/products/{p.get('handle')}", "price": f"{p.get('price', '?')} $",
                    "condition": "",
                    "listing_title": f"{p.get('vendor', '')} - {p.get('title', '')}".strip(" -"),
                    "want": w, "kind": "Title match (check pressing)",
                })
    return matches


WOO_API = "/wp-json/wc/store/v1/products"


def check_woocommerce(store, wants, settings):
    """Read a WooCommerce shop through its public Store API."""
    base = store["url"].rstrip("/")
    matches = []
    for page in range(1, settings.get("shopify_max_pages", 60) + 1):
        r = polite_get(base + WOO_API, params={"per_page": 100, "page": page}, max_tries=3)
        if r.status_code == 400:  # past the last page
            break
        r.raise_for_status()
        products = r.json()
        if not products:
            break
        for p in products:
            if not p.get("is_in_stock", True):
                continue
            name = htmllib.unescape(re.sub(r"<[^>]+>", " ", p.get("name", "")))
            cats = " ".join(c.get("name", "") for c in p.get("categories", []))
            tags = " ".join(t.get("name", "") for t in p.get("tags", []))
            media_text = f"{name} {cats} {tags}"
            prices = p.get("prices", {})
            try:
                minor = int(prices.get("currency_minor_unit", 2))
                price = f"{int(prices.get('price', 0)) / 10 ** minor:.2f} $"
            except (TypeError, ValueError):
                price = "?"
            for w in wants:
                if w["vinyl"] and not is_vinyl_text(media_text):
                    continue
                if text_match(w, f"{name} {tags}"):
                    matches.append({
                        "store": store["name"],
                        "item_id": f"product-{p.get('id')}",
                        "url": p.get("permalink", base),
                        "price": price,
                        "condition": "",
                        "listing_title": name.strip(),
                        "want": w,
                        "kind": "Title match (check pressing)",
                    })
        if len(products) < 100:
            break
    return matches


def detect_platform(base):
    try:
        r = polite_get(base + "/products.json", params={"limit": 1}, max_tries=3)
        if r.ok and "products" in r.json():
            return "shopify"
    except SlowDownError:
        raise
    except Exception:
        pass
    try:
        r = polite_get(base + WOO_API, params={"per_page": 1}, max_tries=3)
        if r.ok and isinstance(r.json(), list):
            return "woocommerce"
    except Exception:
        pass
    return None


def check_auto(store, wants, settings):
    """Detect Shopify or WooCommerce; raise a clear error otherwise."""
    platform = detect_platform(store["url"].rstrip("/"))
    if platform is None:
        raise RuntimeError("site is neither Shopify nor WooCommerce (or blocks automated "
                           "reads) - this one needs a custom reader")
    log(f"  Detected {platform}. You can set `type: {platform}` for this store in stores.yaml.")
    return CHECKERS[platform](store, wants, settings)


CHECKERS = {"discogs": check_discogs_seller, "shopify": check_shopify,
            "woocommerce": check_woocommerce, "auto": check_auto}


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            # A damaged results file (e.g. from an older version): keep a copy, start fresh.
            bad = STATE_FILE.with_name("state.damaged.json")
            try:
                STATE_FILE.replace(bad)
            except OSError:
                pass
            print(f"Results file was damaged; moved to {bad.name} and starting fresh.", flush=True)
    return {"alerted": {}}


def save_state(state):
    """Write to a temporary file first, so a failed save can never damage the results."""
    state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(STATE_FILE)


def match_key(m):
    return f"{m['store']}|{m['item_id']}|{m['want']['release_id']}"


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------

def describe(m):
    w = m["want"]
    line = f"{w['artist']} - {w['title']}"
    details = [m["store"], m["price"]]
    if m["condition"]:
        details.append(m["condition"])
    return line, " | ".join(details), m["kind"]


def send_ntfy(new):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        return None
    url = f"https://ntfy.sh/{topic}"
    if len(new) <= 5:
        for m in new:
            line, details, kind = describe(m)
            session.post(url, data=f"{details}\n{kind}".encode("utf-8"), timeout=30, headers={
                "Title": f"In stock: {line}".encode("utf-8"),
                "Click": m["url"] or "",
                "Tags": "cd",
            }).raise_for_status()
    else:
        body = "\n".join(f"- {describe(m)[0]} @ {m['store']}" for m in new[:20])
        if len(new) > 20:
            body += f"\n... and {len(new) - 20} more (see email)"
        session.post(url, data=body.encode("utf-8"), timeout=30, headers={
            "Title": f"{len(new)} wantlist records in stock in Montreal".encode("utf-8"),
            "Tags": "cd",
        }).raise_for_status()
    log(f"Sent ntfy push for {len(new)} match(es).")
    return True


def send_email(new, errors):
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")
    if not (user and password):
        return None
    to = os.environ.get("EMAIL_TO") or user
    rows_html, rows_txt = [], []
    for m in sorted(new, key=lambda x: (x["store"], x["want"]["artist"])):
        line, details, kind = describe(m)
        rows_html.append(
            f"<tr><td><a href='{m['url']}'><b>{line}</b></a><br>"
            f"<small>{m['listing_title']}</small></td>"
            f"<td>{m['store']}</td><td>{m['price']}</td><td>{m['condition']}</td><td>{kind}</td></tr>")
        rows_txt.append(f"- {line}\n  {details} | {kind}\n  {m['url']}")
    html = ("<h2>New wantlist matches in Montreal</h2>"
            "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse'>"
            "<tr><th>Record</th><th>Store</th><th>Price</th><th>Condition</th><th>Match</th></tr>"
            + "".join(rows_html) + "</table>")
    txt = "New wantlist matches in Montreal\n\n" + "\n".join(rows_txt)
    if errors:
        html += "<p><small>Stores that could not be read this run: " + \
                ", ".join(errors) + "</small></p>"
        txt += "\n\nStores that could not be read this run: " + ", ".join(errors)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Vinyl Watch: {len(new)} wantlist record(s) in stock"
    msg["From"] = user
    msg["To"] = to
    msg.attach(MIMEText(txt, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    with smtplib.SMTP_SSL(host, port) as s:
        s.login(user, password)
        s.sendmail(user, [to], msg.as_string())
    log(f"Sent email to {to} for {len(new)} match(es).")
    return True


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def run(username, notify=True, skip=(), only=None):
    """Check every store. Returns a summary dict; current matches live in state.json."""
    if not username or not os.environ.get("DISCOGS_TOKEN"):
        raise RuntimeError("A Discogs username and token are required.")

    config = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8"))
    settings = config.get("settings", {}) or {}
    state = load_state()
    alerted = state.setdefault("alerted", {})
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state["last_run_started"] = started
    SITEMAP_CACHE.clear()
    SITEMAP_CACHE.update(state.get("sitemap_checked", {}))

    log(f"Browser mode: {'ON' if BROWSER_MODE else 'OFF (turn it on in Settings if Shopify stores refuse)'}")
    log(f"Loading wantlist for {username}...")
    wants = load_wantlist(username)
    log(f"  {len(wants)} records in wantlist.")
    state["wantlist_size"] = len(wants)
    if not wants:
        save_state(state)
        return {"new": [], "errors": [], "wants": 0}

    stores = [st for st in config.get("stores", [])
              if st.get("enabled", True) is not False and st["name"] not in skip
              and (not only or st["name"] == only)]
    new, errors = [], []
    old_status = state.get("store_status", {})
    store_status = {}
    now = datetime.now(timezone.utc)
    min_gap_min = 0 if only else float(settings.get("min_minutes_between_store_reads", 30))

    def record(store, found):
        current = {}
        for m in found:
            current.setdefault(match_key(m), m)
        log(f"  {len(current)} match(es) in stock.")
        store_status[store["name"]] = {"ok": True, "matches": len(current),
                                       "read_at": now.isoformat(timespec="seconds")}
        # Forget matches that are no longer in stock, so a restock alerts again.
        prefix = store["name"] + "|"
        for k in [k for k in alerted if k.startswith(prefix) and k not in current]:
            del alerted[k]
        for k, m in current.items():
            w = m["want"]
            info = {
                "store": m["store"], "artist": w["artist"], "title": w["title"],
                "record": f"{w['artist']} - {w['title']}",
                "release_id": w["release_id"], "thumb": w.get("thumb", ""),
                "url": m["url"], "price": m["price"], "condition": m["condition"],
                "kind": m["kind"], "listing_title": m["listing_title"],
            }
            if k not in alerted:
                info["first_seen"] = started
                new.append(m)
            else:
                info["first_seen"] = alerted[k].get("first_seen", started)
            alerted[k] = info

    def checkpoint():
        state["sitemap_checked"] = SITEMAP_CACHE
        state["store_status"] = {**old_status, **store_status}
        save_state(state)

    def attempt(store):
        """Returns 'ok', 'busy' (site said slow down) or 'error'."""
        try:
            found = CHECKERS[store["type"]](store, wants, settings)
        except Exception as e:  # one broken store shouldn't stop the others
            msg = str(e)
            busy = isinstance(e, SlowDownError) or any(f"{c} " in msg for c in SLOW_DOWN)
            if busy:
                msg = "the site is limiting requests right now; will try again next check"
            store_status[store["name"]] = {"ok": False, "error": msg[:300], "busy": busy}
            log(f"  !! {store['name']}: {msg}")
            return "busy" if busy else "error"
        record(store, found)
        checkpoint()
        return "ok"

    def keep_previous(store, reason):
        prev = old_status.get(store["name"], {})
        n = sum(1 for k in alerted if k.startswith(store["name"] + "|"))
        store_status[store["name"]] = {**prev, "ok": True, "matches": n, "note": reason}

    deferred = []
    for i, store in enumerate(stores, 1):
        log(f"[{i}/{len(stores)}] Checking {store['name']} ({store['type']})...")
        prev = old_status.get(store["name"], {})
        if store["type"] != "discogs" and prev.get("ok") and prev.get("read_at") and min_gap_min > 0:
            age = (now - datetime.fromisoformat(prev["read_at"])).total_seconds() / 60
            if age < min_gap_min:
                log(f"  Read {int(age)} min ago; reusing those results to stay "
                    f"under the store's limits.")
                keep_previous(store, f"results from {int(age)} min ago")
                continue
        if attempt(store) == "busy":
            deferred.append(store)

    # Give busy stores one more chance after the others, once they've cooled down.
    if deferred:
        wait = int(settings.get("busy_store_cooldown_seconds", 180))
        log(f"\n{len(deferred)} store(s) asked us to slow down. Waiting {wait // 60} min, "
            f"then trying them once more...")
        time.sleep(wait)
        for store in deferred:
            MIN_GAP[urlparse(store.get("url", "")).netloc] = 6.0
            log(f"Retrying {store['name']}...")
            if attempt(store) != "ok":
                errors.append(store["name"])
                # Keep the matches it had before, so they don't vanish from the page.
                n = sum(1 for k in alerted if k.startswith(store["name"] + "|"))
                store_status[store["name"]]["matches"] = n
    errors += [st["name"] for st in stores
               if not store_status.get(st["name"], {}).get("ok") and st["name"] not in errors]

    log(f"\n{len(new)} new match(es) this run.")
    for m in new:
        line, details, kind = describe(m)
        log(f"  NEW: {line} | {details} | {kind} | {m['url']}")

    if new and notify:
        configured = delivered = False
        for sender in (send_ntfy, lambda n: send_email(n, errors)):
            try:
                if sender(new):
                    configured = delivered = True
            except Exception as e:
                configured = True
                log(f"  !! Notification failed: {e}")
        if not configured:
            log("  (No phone or email alerts set up - matches are only shown here.)")
        elif not delivered:
            # Nothing got through: forget these so the next run tries again.
            for m in new:
                alerted.pop(match_key(m), None)

    state["last_run_started"] = started
    state["store_status"] = {**old_status, **store_status}
    state["sitemap_checked"] = SITEMAP_CACHE
    save_state(state)
    return {"new": new, "errors": errors, "wants": len(wants)}


def main():
    try:
        run(os.environ.get("DISCOGS_USERNAME"))
    except RuntimeError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
