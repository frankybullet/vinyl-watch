"""
Central crawler: reads each store's catalogue, once per schedule slot, into the
database. Nothing here runs because of a user's search; searching and matching
read only from the database.

Politeness comes from watcher.polite_get: honest user agent, a few seconds
between requests to the same site, back-off on 429/5xx. A store that keeps
asking us to slow down is left alone until its next slot.

Used through vinyl.py:  python vinyl.py crawl [--store SLUG] [--force]
"""

import time

import requests

import db
import watcher
from watcher import log, norm

clock = time.monotonic   # replaced in tests

READERS = {
    "discogs": watcher.read_discogs_seller,
    "shopify": watcher.read_shopify_feed,
    "woocommerce": watcher.read_woocommerce,
}


class Result:
    """What one store crawl produced."""

    def __init__(self, items, complete, out_of_stock_keys=(), how=""):
        self.items, self.complete = items, complete
        self.out_of_stock_keys, self.how = list(out_of_stock_keys), how


def wanted_titles(con):
    """Normalized titles wanted by anyone (used only to choose which products of a
    sitemap-only store are worth checking one by one)."""
    return {norm(r["title"]) for r in con.execute("SELECT DISTINCT title FROM wantlist")} - {""}


def read_shopify_sitemap(con, store, settings, skip=()):
    """Fallback for Shopify stores whose product feed is refused. The sitemap
    lists every product's title but not its stock or price, so only products
    whose title matches someone's wantlist are checked, at most
    sitemap_confirm_cap per crawl: never checked first, then the longest ago.
    The crawl is partial by nature, so nothing unchecked is marked sold."""
    base = store["url"].rstrip("/")
    products = watcher.shopify_sitemap_products(base)
    titles = {t for t in wanted_titles(con) if len(t) >= 4}
    cands = []
    for handle, text in products.items():
        if handle in skip:
            continue
        hay = " " + norm(text + " " + handle.replace("-", " ")) + " "
        if any(f" {t} " in hay for t in titles):
            cands.append(handle)
    known = {r["url"].rsplit("/products/", 1)[-1]: (r["in_stock"], r["last_seen"])
             for r in con.execute("SELECT url, in_stock, last_seen FROM catalogue_items WHERE store_id = ?",
                                  (store["id"],))}
    # Never checked (or seen sold) first, then in stock but checked longest ago.
    cands.sort(key=lambda h: (known.get(h, (0, ""))[0], known.get(h, (0, ""))[1]))
    cap = int(settings.get("sitemap_confirm_cap", 100))
    log(f"  Sitemap lists {len(products):,} products; {len(cands)} match a wanted title; "
        f"checking {min(cap, len(cands))}.")
    items, sold = [], []
    for handle in cands[:cap]:
        try:
            r = watcher.polite_get(f"{base}/products/{handle}.js", max_tries=2)
        except watcher.SlowDownError:
            log("  The store is refusing product pages; keeping what was checked.")
            break
        if not r.ok:
            continue
        item, available = watcher.shopify_js_item(base, handle, r.json())
        item["currency"] = store.get("currency") or "CAD"
        if available:
            items.append(item)
        else:
            sold.append(item["item_key"])
    return Result(items, complete=False, out_of_stock_keys=sold, how="sitemap")


def read_store(con, store, settings):
    kind = store["type"]
    if kind == "auto":
        kind = watcher.detect_platform(store["url"].rstrip("/"))
        if kind is None:
            raise RuntimeError("site is neither Shopify nor WooCommerce (or blocks automated "
                               "reads) - this one needs a custom reader")
        log(f"  Detected {kind}. You can set `type: {kind}` for this store in stores.yaml.")
    if kind == "shopify":
        try:
            listed = set()
            items, complete = watcher.read_shopify_feed(store, settings, handles=listed)
            if not complete:
                # Shopify's feed stops at 25,000 products. For the rest, check
                # the sitemap's products whose title someone wants.
                log(f"  The product feed stops at {len(items):,} in-stock items (Shopify's limit); "
                    "checking the rest through the sitemap...")
                try:
                    extra = read_shopify_sitemap(con, store, settings, skip=listed)
                    return Result(items + extra.items, False, extra.out_of_stock_keys, how="feed + sitemap")
                except Exception as e:
                    log(f"  Sitemap not readable ({e}); keeping the feed's items.")
            return Result(items, complete, how="feed")
        except (watcher.SlowDownError, requests.HTTPError) as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if isinstance(e, requests.HTTPError) and code not in (403, 404, 429):
                raise
            log(f"  Product feed refused ({code or 'too many requests'}); using the sitemap instead...")
            return read_shopify_sitemap(con, store, settings)
    if kind in READERS:
        items, complete = READERS[kind](store, settings)
        return Result(items, complete, how=kind)
    raise RuntimeError(f"no reader for store type {kind!r}")


def crawl_store(con, store, settings):
    """Crawl one store and save what it has. Returns the crawl status:
    'ok', 'busy' (the site asked us to slow down) or 'error'. A failed crawl
    saves nothing, so the previous catalogue stays as it was."""
    # The central crawler reads each store once a day, so it may page further
    # than the old per-user checker (shopify_max_pages also limits WooCommerce).
    settings = {**settings, "shopify_max_pages": int(settings.get("crawl_max_pages", 250))}
    crawl_id = db.start_crawl(con, store["id"])
    try:
        res = read_store(con, store, settings)
    except Exception as e:   # one broken store shouldn't stop the others
        msg = str(e)
        busy = isinstance(e, watcher.SlowDownError) or any(f"{c} " in msg for c in watcher.SLOW_DOWN)
        status = "busy" if busy else "error"
        log(f"  !! {store['name']}: {'the site is limiting requests; will try at the next slot' if busy else msg}")
        db.finish_crawl(con, crawl_id, status, error=msg)
        return status
    db.save_catalogue(con, store["id"], res.items, complete=res.complete,
                      out_of_stock_keys=res.out_of_stock_keys)
    n_stock = con.execute("SELECT COUNT(*) FROM catalogue_items WHERE store_id = ? AND in_stock = 1",
                          (store["id"],)).fetchone()[0]
    log(f"  Saved {len(res.items):,} in-stock items ({res.how}"
        f"{'' if res.complete else ', partial'}); {n_stock:,} in stock in the database.")
    db.finish_crawl(con, crawl_id, "ok", items_seen=len(res.items), complete=res.complete)
    return "ok"


def crawl(con, settings, only=None, force=False, places=None):
    """Crawl every enabled store that is due (or just `only`, a slug).
    force=True ignores the schedule, for testing a store by hand.
    places: if a list of circles ({lat, lon, radius_km}), only stores inside
    them are read (the places the app was used in lately; see areas.looked_places).
    Returns {slug: status} for the stores crawled."""
    stores = [s for s in db.get_stores(con) if s["type"] != "none"]   # "none": map pin only
    if places is not None and not only:
        import areas
        kept = [s for s in stores if areas.in_places(s, places)]
        log(f"Reading only the shops where the app was used lately: {len(kept)} of {len(stores)}.")
        stores = kept
    if only:
        stores = [s for s in stores if s["slug"] == only]
        if not stores:
            raise RuntimeError(f"no enabled store with slug {only!r} (run: python vinyl.py seed)")
    retry = float(settings.get("retry_failed_hours", 6))
    todo = [s for s in stores if force or db.is_due(con, s, retry_failed_hours=retry)]

    # Never-read stores first (e.g. just found by an area search), then the
    # ones read longest ago, so a time budget that runs out leaves the freshest.
    def last_start(s):
        last = db.last_crawl(con, s["id"])
        return (last is not None, last["started_at"] if last else "")
    todo.sort(key=last_start)
    budget = float(settings.get("crawl_budget_minutes", 0)) * 60   # 0 = no limit
    started = clock()
    log(f"{len(todo)} of {len(stores)} store(s) due for a crawl.")
    out = {}
    for i, store in enumerate(todo, 1):
        if budget and clock() - started > budget:
            log(f"Time budget used up: {len(todo) - i + 1} store(s) left for the next run.")
            break
        log(f"[{i}/{len(todo)}] {store['name']} ({store['type']})...")
        out[store["slug"]] = crawl_store(con, store, settings)
    return out
