"""Crawler tests with fake store websites (tests/fakes.py). Run: python -m pytest tests"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from datetime import datetime, timedelta, timezone

import pytest

import crawler
import db
import watcher
from fakes import FakeResponse, FakeWeb, discogs_listing, shopify_product

SETTINGS = {"shopify_max_pages": 5, "discogs_max_pages": 100, "sitemap_confirm_cap": 100}
SHOP = "https://shop.example"


@pytest.fixture
def con():
    return db.connect(":memory:")


@pytest.fixture
def web(monkeypatch):
    w = FakeWeb({})
    monkeypatch.setattr(watcher, "polite_get", w.get)
    monkeypatch.setattr(watcher, "log", lambda msg: None)
    monkeypatch.setattr(crawler, "log", lambda msg: None)
    return w


def add_shop(con, slug="shop", type_="shopify", **kw):
    db.upsert_store(con, slug, name=slug.title(), type=type_, url=SHOP, lat=45.5, lon=-73.6, **kw)
    return db.get_store(con, slug)


def stock(con, store):
    return {r["item_key"]: r for r in con.execute(
        "SELECT * FROM catalogue_items WHERE store_id = ? AND in_stock = 1", (store["id"],))}


def test_shopify_feed_saves_in_stock_products_only(con, web):
    st = add_shop(con)
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = {"products": [
        shopify_product(1, "Plastic Beach", "Gorillaz", price="37.99"),
        shopify_product(2, "Madvillainy", "Madvillain", available=False)]}
    assert crawler.crawl_store(con, st, SETTINGS) == "ok"
    items = stock(con, st)
    assert list(items) == ["product-1"]
    it = items["product-1"]
    assert it["price_cents"] == 3799 and it["url"] == f"{SHOP}/products/p1"
    assert "Gorillaz" in it["match_text"]
    last = db.last_crawl(con, st["id"])
    assert last["status"] == "ok" and last["complete"] == 1 and last["items_seen"] == 1


def test_shopify_pages_and_collections(con, web):
    st = add_shop(con, collections=["new", "used"])
    web.routes[f"{SHOP}/collections/new/products.json?limit=250&page=1"] = {
        "products": [shopify_product(i, f"Album {i}") for i in range(250)]}
    web.routes[f"{SHOP}/collections/new/products.json?limit=250&page=2"] = {
        "products": [shopify_product(999, "Last one")]}
    web.routes[f"{SHOP}/collections/used/products.json?limit=250&page=1"] = {
        "products": [shopify_product(999, "Last one"), shopify_product(1000, "Used one")]}
    crawler.crawl_store(con, st, SETTINGS)
    assert len(stock(con, st)) == 252     # duplicates across collections counted once


def test_failed_crawl_keeps_previous_catalogue(con, web):
    st = add_shop(con)
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = {"products": [shopify_product(1, "One")]}
    crawler.crawl_store(con, st, SETTINGS)
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = FakeResponse(500, {}, url=SHOP)
    assert crawler.crawl_store(con, st, SETTINGS) == "error"
    assert list(stock(con, st)) == ["product-1"]


def test_slow_down_is_busy_and_saves_nothing(con, web):
    st = add_shop(con, type_="woocommerce")
    web.routes[f"{SHOP}/wp-json/wc/store/v1/products"] = watcher.SlowDownError("shop kept asking us to slow down")
    assert crawler.crawl_store(con, st, SETTINGS) == "busy"
    assert stock(con, st) == {}
    assert db.last_crawl(con, st["id"])["status"] == "busy"


def test_sold_item_disappears_on_next_full_crawl(con, web):
    st = add_shop(con)
    url = f"{SHOP}/products.json?limit=250&page=1"
    web.routes[url] = {"products": [shopify_product(1, "One"), shopify_product(2, "Two")]}
    crawler.crawl_store(con, st, SETTINGS)
    web.routes[url] = {"products": [shopify_product(1, "One")]}
    crawler.crawl_store(con, st, SETTINGS)
    assert list(stock(con, st)) == ["product-1"]


def test_woocommerce(con, web):
    st = add_shop(con, type_="woocommerce")
    web.routes[f"{SHOP}/wp-json/wc/store/v1/products?page=1&per_page=100"] = [
        {"id": 7, "name": "Dan Deacon &#8211; Spiderman of the Rings", "is_in_stock": True,
         "permalink": f"{SHOP}/p/7", "categories": [{"name": "Vinyle"}], "tags": [],
         "prices": {"price": "2999", "currency_minor_unit": 2, "currency_code": "CAD"}},
        {"id": 8, "name": "Sold out", "is_in_stock": False}]
    crawler.crawl_store(con, st, SETTINGS)
    items = stock(con, st)
    assert list(items) == ["product-7"] and items["product-7"]["price_cents"] == 2999
    assert items["product-7"]["title"] == "Dan Deacon – Spiderman of the Rings"


def test_auto_detects_woocommerce(con, web):
    st = add_shop(con, type_="auto")
    web.routes[f"{SHOP}/wp-json/wc/store/v1/products?per_page=1"] = [{"id": 1}]
    web.routes[f"{SHOP}/wp-json/wc/store/v1/products?page=1&per_page=100"] = [
        {"id": 1, "name": "One", "is_in_stock": True, "prices": {"price": "1000"}}]
    assert crawler.crawl_store(con, st, SETTINGS) == "ok"
    assert list(stock(con, st)) == ["product-1"]


def test_discogs_seller(con, web, monkeypatch):
    monkeypatch.setenv("DISCOGS_TOKEN", "test-token")
    db.upsert_store(con, "dsell", name="D", type="discogs", seller="dsell", lat=45.5, lon=-73.6)
    st = db.get_store(con, "dsell")
    base = "https://api.discogs.com/users/dsell/inventory"
    q = "?page={}&per_page=100&sort=listed&sort_order=desc&status=For Sale"
    web.routes[base + q.format(1)] = {"pagination": {"items": 3, "pages": 2},
                                       "listings": [discogs_listing(1, 111, "Gorillaz", "Plastic Beach"),
                                                    discogs_listing(2, 222, "Madvillain", "Madvillainy",
                                                                    price=25.5, currency="USD")]}
    web.routes[base + q.format(2)] = {"pagination": {"items": 3, "pages": 2},
                                       "listings": [discogs_listing(3, 333, "X", "Y")]}
    assert crawler.crawl_store(con, st, SETTINGS) == "ok"
    items = stock(con, st)
    assert set(items) == {"listing-1", "listing-2", "listing-3"}
    assert items["listing-1"]["release_id"] == 111
    assert items["listing-2"]["price_cents"] == 2550 and items["listing-2"]["currency"] == "USD"
    assert db.last_crawl(con, st["id"])["complete"] == 1


SITEMAP = f"""<sitemapindex><sitemap><loc>{SHOP}/sitemap_products_1.xml?from=1&amp;to=9</loc></sitemap></sitemapindex>"""
PRODUCTS_XML = f"""<urlset>
<url><loc>{SHOP}/products/plastic-beach</loc><image:image><image:title>Gorillaz - Plastic Beach</image:title></image:image></url>
<url><loc>{SHOP}/products/madvillainy</loc><image:image><image:title>Madvillain - Madvillainy</image:title></image:image></url>
<url><loc>{SHOP}/products/random</loc><image:image><image:title>Someone - Something Else</image:title></image:image></url>
</urlset>"""


def test_shopify_sitemap_fallback_checks_only_wanted_titles(con, web):
    st = add_shop(con)
    db.replace_wantlist(con, "me", [{"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach"},
                                    {"release_id": 2, "artist": "Madvillain", "title": "Madvillainy"}])
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = FakeResponse(403, {}, url=SHOP)
    web.routes[f"{SHOP}/sitemap.xml"] = FakeResponse(200, text=SITEMAP)
    web.routes[f"{SHOP}/sitemap_products_1.xml?from=1&to=9"] = FakeResponse(200, text=PRODUCTS_XML)
    web.routes[f"{SHOP}/products/plastic-beach.js"] = {"id": 10, "title": "Plastic Beach", "vendor": "Gorillaz",
                                                       "available": True, "price": 3500, "type": "Vinyl", "tags": []}
    web.routes[f"{SHOP}/products/madvillainy.js"] = {"id": 11, "title": "Madvillainy", "vendor": "Madvillain",
                                                     "available": False, "price": 3000, "type": "Vinyl", "tags": []}
    assert crawler.crawl_store(con, st, SETTINGS) == "ok"
    assert not any("random" in c for c in web.calls)       # unwanted products never fetched
    assert list(stock(con, st)) == ["product-10"]
    assert db.last_crawl(con, st["id"])["complete"] == 0


def test_sitemap_partial_crawl_does_not_mark_unchecked_items_sold(con, web):
    st = add_shop(con)
    db.save_catalogue(con, st["id"], [{"item_key": "product-99", "title": "Other", "match_text": "Other",
                                       "url": f"{SHOP}/products/other"}])
    db.replace_wantlist(con, "me", [{"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach"}])
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = FakeResponse(404, {}, url=SHOP)
    web.routes[f"{SHOP}/sitemap.xml"] = FakeResponse(200, text=SITEMAP)
    web.routes[f"{SHOP}/sitemap_products_1.xml?from=1&to=9"] = FakeResponse(200, text=PRODUCTS_XML)
    web.routes[f"{SHOP}/products/plastic-beach.js"] = {"id": 10, "title": "Plastic Beach", "vendor": "Gorillaz",
                                                       "available": True, "price": 3500, "tags": []}
    crawler.crawl_store(con, st, SETTINGS)
    assert set(stock(con, st)) == {"product-10", "product-99"}


def test_sitemap_cap(con, web):
    st = add_shop(con)
    db.replace_wantlist(con, "me", [{"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach"},
                                    {"release_id": 2, "artist": "Madvillain", "title": "Madvillainy"}])
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = FakeResponse(403, {}, url=SHOP)
    web.routes[f"{SHOP}/sitemap.xml"] = FakeResponse(200, text=SITEMAP)
    web.routes[f"{SHOP}/sitemap_products_1.xml?from=1&to=9"] = FakeResponse(200, text=PRODUCTS_XML)
    crawler.crawl_store(con, st, {**SETTINGS, "sitemap_confirm_cap": 1})
    assert sum(c.endswith(".js") for c in web.calls) == 1


def test_schedule_one_crawl_per_slot(con, web):
    st = add_shop(con, crawl_every_hours=24)
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = {"products": []}
    assert crawler.crawl(con, SETTINGS) == {"shop": "ok"}
    assert crawler.crawl(con, SETTINGS) == {}                       # not due again yet
    assert crawler.crawl(con, SETTINGS, force=True) == {"shop": "ok"}
    later = datetime.now(timezone.utc) + timedelta(hours=23, minutes=30)
    assert db.is_due(con, st, now=later)                           # daily slot, a little early is fine
    assert not db.is_due(con, st, now=datetime.now(timezone.utc) + timedelta(hours=12))


def test_failed_store_retried_sooner(con, web):
    st = add_shop(con, crawl_every_hours=24)
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = FakeResponse(500, {}, url=SHOP)
    crawler.crawl(con, SETTINGS)
    now = datetime.now(timezone.utc)
    assert not db.is_due(con, st, now=now + timedelta(hours=2), retry_failed_hours=6)
    assert db.is_due(con, st, now=now + timedelta(hours=6), retry_failed_hours=6)


def test_crawl_unknown_store_slug(con, web):
    with pytest.raises(RuntimeError):
        crawler.crawl(con, SETTINGS, only="nope")


def test_page_limit_makes_crawl_partial(con, web):
    st = add_shop(con)
    full = {"products": [shopify_product(i, f"Album {i}") for i in range(250)]}
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = full
    crawler.crawl_store(con, st, {**SETTINGS, "crawl_max_pages": 1})
    assert db.last_crawl(con, st["id"])["complete"] == 0
    web.routes[f"{SHOP}/products.json?limit=250&page=2"] = {"products": []}
    crawler.crawl_store(con, st, {**SETTINGS, "crawl_max_pages": 2})
    assert db.last_crawl(con, st["id"])["complete"] == 1


def test_honest_user_agent():
    assert watcher.USER_AGENT.startswith("VinylWatchMontreal/")
    assert "Mozilla" not in watcher.USER_AGENT


def test_pin_only_stores_are_never_crawled(monkeypatch):
    con = db.connect(":memory:")
    db.upsert_store(con, "pin", name="Pin", type="none", url="https://pin.example", lat=45.5, lon=-73.6)
    def boom(*a, **k):
        raise AssertionError("a pin-only store was read")
    monkeypatch.setattr(crawler, "read_store", boom)
    assert crawler.crawl(con, {}) == {}
    assert crawler.crawl(con, {}, force=True) == {}
    with pytest.raises(RuntimeError):
        crawler.crawl(con, {}, only="pin")


def test_never_read_first_and_time_budget(monkeypatch):
    con = db.connect(":memory:")
    old = db.upsert_store(con, "old", name="Old", type="shopify", url="https://old.example")
    db.upsert_store(con, "new", name="New", type="shopify", url="https://new.example")
    db.finish_crawl(con, db.start_crawl(con, old), "error")
    con.execute("UPDATE crawls SET started_at = '2000-01-01T00:00:00+00:00'")
    order = []
    monkeypatch.setattr(crawler, "crawl_store", lambda c, st, s: order.append(st["slug"]) or "ok")
    monkeypatch.setattr(crawler, "log", lambda m: None)
    assert list(crawler.crawl(con, {})) == ["new", "old"] and order == ["new", "old"]
    ticks = iter([0, 0, 10_000])           # start, before store 1, before store 2
    monkeypatch.setattr(crawler, "clock", lambda: next(ticks))
    order.clear()
    assert list(crawler.crawl(con, {"crawl_budget_minutes": 60}, force=True)) == ["new"]


def test_shopify_feed_limit_then_sitemap_for_the_rest(con, web, monkeypatch):
    """Shopify's feed stops at 25,000 products (page 100); page 101 is refused
    with 400. Stop there and check wanted titles beyond it via the sitemap."""
    monkeypatch.setattr(watcher, "SHOPIFY_PAGE_LIMIT", 1)   # 1 page of 250 stands for 100
    st = add_shop(con)
    db.replace_wantlist(con, "me", [{"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach"},
                                    {"release_id": 2, "artist": "Madvillain", "title": "Madvillainy"}])
    page = [shopify_product(i, f"Record {i}") for i in range(1000, 1249)]
    page.append(shopify_product(500, "Madvillainy", "Madvillain", available=False, handle="madvillainy"))
    web.routes[f"{SHOP}/products.json?limit=250&page=1"] = {"products": page}
    web.routes[f"{SHOP}/products.json?limit=250&page=2"] = FakeResponse(400, {"errors": "Page * Limit exceeds the 25000 limit."}, url=SHOP)
    web.routes[f"{SHOP}/sitemap.xml"] = FakeResponse(200, text=SITEMAP)
    web.routes[f"{SHOP}/sitemap_products_1.xml?from=1&to=9"] = FakeResponse(200, text=PRODUCTS_XML)
    web.routes[f"{SHOP}/products/plastic-beach.js"] = {"id": 10, "title": "Plastic Beach", "vendor": "Gorillaz",
                                                       "available": True, "price": 3500, "type": "Vinyl", "tags": []}
    assert crawler.crawl_store(con, st, SETTINGS) == "ok"
    assert not any("page=2" in c for c in web.calls)           # never asks past the limit
    assert not any("madvillainy.js" in c for c in web.calls)   # the feed already showed it (sold out)
    items = stock(con, st)
    assert len(items) == 250 and "product-10" in items
    assert db.last_crawl(con, st["id"])["complete"] == 0


def test_crawl_reads_only_shops_in_looked_at_places(con, web):
    """The daily run reads only the shops where the app was used lately."""
    db.upsert_store(con, "mtl", name="Mtl", type="shopify", url="https://mtl.example", lat=45.52, lon=-73.58)
    db.upsert_store(con, "nyc", name="Nyc", type="shopify", url="https://nyc.example", lat=40.73, lon=-73.99)
    for host in ("mtl", "nyc"):
        web.routes[f"https://{host}.example/products.json?limit=250&page=1"] = {"products": [shopify_product(1, "X")]}
    assert set(crawler.crawl(con, SETTINGS, places=[{"lat": 40.74, "lon": -73.98, "radius_km": 5}])) == {"nyc"}
    assert set(crawler.crawl(con, SETTINGS, places=[])) == set()            # looking nowhere: nothing read
    assert set(crawler.crawl(con, SETTINGS, places=None)) == {"mtl"}        # unknown: every due shop (nyc read already)
