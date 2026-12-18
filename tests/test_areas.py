"""Area search ("Find record stores here"): areas.py and functions/api/areas.js. No network.
Run: python -m pytest tests"""
import json, os, shutil, subprocess, sys, tomllib
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import areas
import db
import push
import watcher
from fakes import FakeResponse, FakeWeb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")
PARIS = (48.8606, 2.3708)
T0 = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)

OVERPASS = {"elements": [
    {"type": "node", "lat": 48.8611, "lon": 2.3702,
     "tags": {"shop": "music", "name": "Betino's Record Shop", "website": "http://www.betinos.com/",
              "addr:housenumber": "32", "addr:street": "Rue Saint-Sébastien", "addr:postcode": "75011",
              "addr:city": "Paris", "addr:country": "FR"}},
    {"type": "way", "center": {"lat": 48.86111, "lon": 2.37021},       # same shop, drawn as a building
     "tags": {"shop": "music", "name": "Betino's Record Shop"}},
    {"type": "node", "lat": 48.8650, "lon": 2.3800, "tags": {"shop": "music", "name": "Blazing",
                                                             "website": "https://blazingmusicshop.com"}},
    {"type": "node", "lat": 48.8600, "lon": 2.3700, "tags": {"shop": "music"}},   # no name: skipped
]}


def test_overpass_parsing_dedupes_and_sorts():
    shops = areas.shops_from_overpass(OVERPASS, *PARIS)
    assert [s["name"] for s in shops] == ["Betino's Record Shop", "Blazing"]
    b = shops[0]
    assert b["address"] == "32 Rue Saint-Sébastien, 75011 Paris" and b["country"] == "FR"
    assert b["website"] == "http://www.betinos.com/"
    assert "around:1500,48.86060,2.37080" in areas.overpass_query(*PARIS, 1.5)


@pytest.fixture
def web(monkeypatch):
    w = FakeWeb({})
    monkeypatch.setattr(watcher, "polite_get", w.get)
    monkeypatch.setattr(watcher, "log", lambda m: None)
    monkeypatch.setattr(areas, "log", lambda m: None)
    return w


def test_probe_shopify_with_its_currency(web):
    web.routes.update({
        "https://shop.example/": FakeResponse(200, text='<script src="//cdn.shopify.com/x.js"></script>'),
        "https://shop.example/products.json?limit=1": {"products": [{"id": 1}]},
        "https://shop.example/cart.js": {"currency": "EUR"},
    })
    p = areas.probe("shop.example/about")
    assert (p["type"], p["url"], p["currency"]) == ("shopify", "https://shop.example", "EUR")


def test_probe_woocommerce(web):
    web.routes.update({
        "https://woo.example/": FakeResponse(200, text="<link href='/wp-content/plugins/woocommerce/x.css'>"),
        f"https://woo.example{watcher.WOO_API}?per_page=1": [{"id": 3}],
    })
    assert areas.probe("https://woo.example")["type"] == "woocommerce"


def test_probe_discogs_link_needs_listings(web, monkeypatch):
    web.routes["https://d.example/"] = FakeResponse(200, text='<a href="https://www.discogs.com/fr/seller/EmptyShop/profile">'
                                                              '<a href="https://www.discogs.com/seller/RealShop/profile">')
    counts = {"EmptyShop": 0, "RealShop": 1234}
    monkeypatch.setattr(watcher, "discogs_get", lambda path, params=None: {"pagination": {"items": counts[path.split("/")[2]]}})
    p = areas.probe("https://d.example")
    assert (p["type"], p["seller"]) == ("discogs", "RealShop")


def test_probe_social_pages_and_bad_urls_are_pins(web):
    assert areas.probe("https://www.facebook.com/shop")["type"] == "none"
    assert areas.probe(None)["type"] == "none"
    assert areas.probe("javascript:alert(1)")["type"] == "none"
    assert web.calls == []                    # nothing was fetched for those


def test_probe_unreadable_site(web):
    web.routes["https://plain.example/"] = FakeResponse(200, text="<html>Drupal</html>")
    assert areas.probe("https://plain.example")["type"] == "none"


def fake_discogs(users, ships_from):
    def get(path, params=None):
        name = path.split("/")[2].lower()
        if name not in users:
            raise RuntimeError("404")
        if path.endswith("/inventory"):
            return {"listings": [{"ships_from": ships_from.get(name)}]}
        return users[name]
    return get


def test_guess_discogs_seller_precision(monkeypatch):
    monkeypatch.setattr(watcher, "discogs_get", fake_discogs({
        "betinosrecordshop": {"username": "BetinosRecordShop", "location": "", "num_for_sale": 868},
        "listenrecords": {"username": "listenrecords", "location": "Glasgow, Scotland", "num_for_sale": 194},
        "tinyshop": {"username": "tinyshop", "location": "Paris", "num_for_sale": 3},
        "farawayrecords": {"username": "farawayrecords", "location": "", "num_for_sale": 500},
    }, {"betinosrecordshop": "France", "farawayrecords": "Germany"}))
    assert areas.guess_discogs_seller("Betino's Record Shop", "Paris", "France")["seller"] == "BetinosRecordShop"
    assert areas.guess_discogs_seller("Listen! Records", "Paris", "France") is None     # Glasgow
    assert areas.guess_discogs_seller("Tiny Shop", "Paris", "France") is None           # 3 listings
    assert areas.guess_discogs_seller("Faraway Records", "Paris", "France") is None     # ships from Germany
    assert areas.guess_discogs_seller("Betino's Record Shop", "Paris", None) is None    # country unknown


def test_same_store():
    st = {"name": "Aux 33 Tours", "lat": 45.53071, "lon": -73.57696, "url": "https://aux33tours.com"}
    shop = {"name": "Aux 33 tours", "lat": 45.5308, "lon": -73.5771, "website": None}
    assert areas.same_store(shop, st)
    assert areas.same_store({"name": "Other", "lat": 45.535, "lon": -73.57, "website": "https://www.aux33tours.com/x"}, st)
    assert not areas.same_store({"name": "Freeson Rock", "lat": 45.53129, "lon": -73.5763, "website": None}, st)


def discover_setup(monkeypatch, shops):
    monkeypatch.setattr(areas, "find_shops", lambda lat, lon, r: [dict(s) for s in shops])
    monkeypatch.setattr(areas, "area_country", lambda lat, lon: "France")
    monkeypatch.setattr(areas, "log", lambda m: None)
    kinds = {"https://blazingmusicshop.com": {"type": "shopify", "url": "https://blazingmusicshop.com",
                                              "seller": None, "currency": "EUR", "how": "Shopify shop"}}
    monkeypatch.setattr(areas, "probe", lambda url: kinds.get(url, {"type": "none", "url": url, "seller": None,
                                                                    "currency": None, "how": "nothing"}))
    monkeypatch.setattr(areas, "guess_discogs_seller",
                        lambda name, city, country: {"seller": "BetinosRecordShop", "count": 868} if "Betino" in name else None)


def test_discover_adds_new_shops_once(monkeypatch):
    con = db.connect(":memory:")
    shops = areas.shops_from_overpass(OVERPASS, *PARIS)
    discover_setup(monkeypatch, shops)
    res = areas.discover(con, *PARIS, 1.5, {"area_active_days": 30}, area_id="a" * 16, requested_by="me", now=T0)
    assert (res["label"], res["found"], res["readable"]) == ("Paris", 2, 2)
    b = db.get_store(con, "betino-s-record-shop")
    assert (b["type"], b["seller"], b["origin"], b["currency"], b["area_id"]) == \
        ("discogs", "BetinosRecordShop", "found", "EUR", "a" * 16)
    assert db.get_store(con, "blazing")["currency"] == "EUR"
    area = con.execute("SELECT * FROM areas").fetchone()
    assert area["active_until"].startswith("2027-01-15") and area["requested_by"] == "me"
    again = areas.discover(con, *PARIS, 1.5, area_id="b" * 16, now=T0)       # asked again: nothing new
    assert again["new"] == [] and again["readable"] == 2


def test_discover_skips_hand_listed_stores(monkeypatch):
    con = db.connect(":memory:")
    db.upsert_store(con, "betinos", name="Betino's", type="discogs", seller="BetinosRecordShop",
                    lat=48.8611, lon=2.3702)
    discover_setup(monkeypatch, areas.shops_from_overpass(OVERPASS, *PARIS))
    res = areas.discover(con, *PARIS, 1.5, now=T0)
    assert res["new"] == ["blazing"] and res["found"] == 2


def test_found_stores_switch_off_when_the_area_expires(monkeypatch):
    con = db.connect(":memory:")
    discover_setup(monkeypatch, areas.shops_from_overpass(OVERPASS, *PARIS))
    areas.discover(con, *PARIS, 1.5, {"area_active_days": 30}, now=T0)
    assert len(db.get_stores(con)) == 2
    assert areas.retire_expired(con, T0 + timedelta(days=31)) == 0
    assert db.get_stores(con) == []                      # not crawled, searched or shown any more
    areas.discover(con, *PARIS, 1.5, {"area_active_days": 30}, now=T0 + timedelta(days=40))
    assert len(db.get_stores(con)) == 2                  # asked again: back on


def test_seeding_leaves_found_stores_alone(tmp_path, monkeypatch):
    con = db.connect(":memory:")
    discover_setup(monkeypatch, areas.shops_from_overpass(OVERPASS, *PARIS))
    areas.discover(con, *PARIS, 1.5, now=T0)
    f = tmp_path / "stores.yaml"
    f.write_text("stores:\n  - name: Hand\n    type: none\n    lat: 45.5\n    lon: -73.6\n")
    db.seed_stores(con, f)
    assert {s["slug"] for s in db.get_stores(con)} == {"hand", "betino-s-record-shop", "blazing"}


def test_euro_prices():
    assert watcher.format_price({"price_cents": 2550, "currency": "EUR"}) == "25.50 €"
    assert watcher.format_price({"price_cents": 2550, "currency": "CAD"}) == "25.50 $"
    assert watcher.format_price({"price_cents": 2550, "currency": "USD"}) == "25.50 USD"


def test_shopify_feed_uses_the_store_currency(monkeypatch):
    from fakes import shopify_product
    monkeypatch.setattr(watcher, "shopify_products", lambda url, coll, pages: [shopify_product(1, "Air - Moon Safari")])
    items, _ = watcher.read_shopify_feed({"url": "https://x.example", "currency": "EUR"}, {})
    assert items[0]["currency"] == "EUR"
    items, _ = watcher.read_shopify_feed({"url": "https://x.example"}, {})
    assert items[0]["currency"] == "CAD"


class FakeCF:
    def __init__(self, entries):
        self.kv, self.writes = dict(entries), []

    def ok(self):
        return True

    def namespace(self, create=True):
        return "ns"

    def entries(self, ns, prefix):
        return [(k, v) for k, v in self.kv.items() if k.startswith(prefix)]

    def subscriptions(self, ns):
        return self.entries(ns, "sub:")

    def put(self, ns, key, value, ttl_days=60):
        self.kv[key] = value
        self.writes.append((key, value.get("status")))

    def delete(self, ns, key):
        self.kv.pop(key)


def test_requests_from_the_app(monkeypatch):
    con = db.connect(":memory:")
    discover_setup(monkeypatch, areas.shops_from_overpass(OVERPASS, *PARIS))
    req = {"id": "c" * 16, "lat": PARIS[0], "lon": PARIS[1], "radius_km": 1.5, "user": "me", "status": "queued"}
    cf = FakeCF({"area:" + "c" * 16: req, "area:old": {**req, "status": "done"},
                 "area:bad": {**req, "id": "d" * 16, "lat": "nowhere"},
                 "sub:1": {"user": "me", "subscription": {"endpoint": "e"}}})
    notes = areas.process_requests(con, {}, cf, now=T0)
    assert [n["id"] for n in notes] == ["c" * 16]
    assert ("area:" + "c" * 16, "searching") in cf.writes and cf.kv["area:" + "c" * 16]["status"] == "reading"
    assert cf.kv["area:bad"]["status"] == "failed" and cf.kv["area:old"]["status"] == "done"
    notes[0]["in_stock"] = 4
    sent = []
    monkeypatch.setattr(push, "log", lambda m: None)
    areas.finish_requests(json.loads(json.dumps(notes)), cf, "ns", lambda sub, msg: sent.append(msg))
    assert cf.kv["area:" + "c" * 16]["status"] == "done"
    assert cf.kv["area:" + "c" * 16]["result"] == {"label": "Paris", "found": 2, "readable": 2, "in_stock": 4}
    assert sent[0]["title"] == "Paris: 2 record stores found"
    assert "4 of your wantlist records in stock" in sent[0]["body"]
    assert sent[0]["url"] == "./#@48.86060,2.37080,1.5"


def test_no_cloudflare_no_requests():
    class Off:
        def ok(self):
            return False
    assert areas.process_requests(db.connect(":memory:"), {}, Off()) == []


def test_upgrade_from_schema_2(tmp_path):
    import sqlite3
    path = tmp_path / "v2.db"
    con = sqlite3.connect(path)
    con.executescript("""CREATE TABLE stores (id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
        type TEXT NOT NULL, url TEXT, seller TEXT, collections TEXT, address TEXT, lat REAL, lon REAL,
        enabled INTEGER NOT NULL DEFAULT 1, crawl_every_hours REAL NOT NULL DEFAULT 24, notes TEXT);
        INSERT INTO stores (slug, name, type) VALUES ('old', 'Old', 'shopify');
        PRAGMA user_version = 2;""")
    con.close()
    con = db.connect(path)
    s = db.get_store(con, "old")
    assert s["origin"] == "yaml" and s["currency"] is None and s["area_id"] is None
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION


def test_wrangler_toml_has_the_repo(tmp_path):
    f = tmp_path / "wrangler.toml"
    push.write_wrangler_toml("ns1", f, repo="someone/vinyl-watch")
    t = tomllib.loads(f.read_text())
    assert t["vars"] == {"GITHUB_REPO": "someone/vinyl-watch"} and t["kv_namespaces"][0]["id"] == "ns1"
    push.write_wrangler_toml("ns1", f, repo='bad"repo')
    assert "vars" not in tomllib.loads(f.read_text())


AREAS_TEST = r"""
const mod = await import(process.argv[2]);
const kv = new Map();
const dispatched = [];
globalThis.fetch = async (url, opts) => { dispatched.push([url, JSON.parse(opts.body), opts.headers.Authorization]); return new Response(null, { status: 204 }); };
const env = { GITHUB_TOKEN: "tok", GITHUB_REPO: "me/vinyl-watch",
              SUBS: { get: async (k) => kv.get(k) ?? null, put: async (k, v) => kv.set(k, v) } };
kv.set("member:me", JSON.stringify({ user: "Me", token: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" }));
const post = async (b) => { const r = await mod.onRequestPost({ request: new Request("https://x.dev/api/areas",
  { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) }), env });
  return [r.status, await r.json()]; };
const good = { lat: 48.86, lon: 2.37, radius_km: 3, user: "me", key: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" };
const out = {};
out.stranger = (await post({ ...good, user: "stranger" }))[0];
out.noUser = (await post({ ...good, user: undefined }))[0];
out.badRadius = (await post({ ...good, radius_km: -1 }))[0];
out.badPlace = (await post({ ...good, lat: "x" }))[0];
out.badUser = (await post({ ...good, user: "<me>" }))[0];
const [st, body] = await post({ ...good, label: "Paris <b>11</b>" });
out.ok = [st, body.started, /^[a-f0-9]{16}$/.test(body.id)];
const rec = JSON.parse(kv.get("area:" + body.id));
out.rec = [rec.status, rec.user, rec.radius_km, rec.label];
out.dispatch = dispatched.map(([u, b, a]) => [u, b.ref, a]);
const [, big] = await post({ ...good, radius_km: 80 });          // a wide view: capped, not refused
out.capped = JSON.parse(kv.get("area:" + big.id)).radius_km;
for (let i = 0; i < 8; i++) await post(good);
out.limit = (await post(good))[0];
const get = async (q) => { const r = await mod.onRequestGet({ request: new Request("https://x.dev/api/areas?" + q), env });
  return [r.status, await r.json()]; };
const [gs, g] = await get("id=" + body.id);
out.get = [gs, g.status, "lat" in g];
out.getBad = (await get("id=../../x"))[0];
out.notSetUp = (await mod.onRequestPost({ request: new Request("https://x.dev/api/areas", { method: "POST", body: "{}" }), env: {} })).status;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_areas_function(tmp_path):
    mod = tmp_path / "areas.mjs"
    shutil.copy(os.path.join(ROOT, "functions", "api", "areas.js"), mod)
    t = tmp_path / "t.mjs"
    t.write_text(AREAS_TEST)
    out = json.loads(subprocess.run([NODE, str(t), mod.as_uri()], capture_output=True, text=True, check=True).stdout)
    assert out["stranger"] == 403 and out["noUser"] == 400 and out["badRadius"] == 400
    assert out["badPlace"] == 400 and out["badUser"] == 400 and out["capped"] == 25
    assert out["ok"] == [200, True, True]
    assert out["rec"] == ["queued", "me", 3, "Paris b11/b"]
    assert out["dispatch"][0] == ["https://api.github.com/repos/me/vinyl-watch/actions/workflows/crawl.yml/dispatches",
                                  "main", "Bearer tok"]
    assert out["limit"] == 429
    assert out["get"] == [200, "queued", False]          # status only, not the place
    assert out["getBad"] == 400 and out["notSetUp"] == 503


def test_us_sellers_use_discogs_full_country_name(monkeypatch):
    """Discogs listings say ships_from 'United States' (not 'US')."""
    monkeypatch.setattr(watcher, "discogs_get", fake_discogs(
        {"recordstorechicago": {"username": "RecordStoreChicago", "location": "Chicago, IL", "num_for_sale": 300}},
        {"recordstorechicago": "United States"}))
    assert areas.guess_discogs_seller("Record Store Chicago", "Chicago", "United States")["seller"] == "RecordStoreChicago"


def test_instrument_shops_are_left_out():
    data = {"elements": [
        {"type": "node", "lat": 41.9, "lon": -87.67, "tags": {"shop": "music", "name": "Ave N Guitars"}},
        {"type": "node", "lat": 48.88, "lon": 2.33, "tags": {"shop": "music", "name": "La Flûte de Pan - Partitions"}},
        {"type": "node", "lat": 48.86, "lon": 2.37, "tags": {"shop": "music", "name": "Étoile Music School"}},
        {"type": "node", "lat": 41.91, "lon": -87.68, "tags": {"shop": "music", "name": "Shuga Records"}},
        {"type": "node", "lat": 41.92, "lon": -87.69, "tags": {"shop": "music", "name": "Guitar Vinyl Records"}},
    ]}
    assert [s["name"] for s in areas.shops_from_overpass(data, 41.9, -87.67)][:2] == ["Shuga Records", "Guitar Vinyl Records"]
    assert len(areas.shops_from_overpass(data, 41.9, -87.67)) == 2


class Resp:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_busy_map_server_falls_back_to_a_mirror(monkeypatch):
    calls = []

    def post(url, data=None, timeout=None):
        calls.append(url)
        return Resp(502) if "overpass-api.de" in url else Resp(200, OVERPASS)
    monkeypatch.setattr(watcher.session, "post", post)
    monkeypatch.setattr(areas, "log", lambda m: None)
    assert [s["name"] for s in areas.find_shops(*PARIS, 1.5)] == ["Betino's Record Shop", "Blazing"]
    assert len(calls) == 2 and "kumi" in calls[1]


NOMINATIM = [
    {"category": "shop", "type": "music", "name": "Shuga Records", "lat": "41.9095", "lon": "-87.6770",
     "address": {"house_number": "1272", "road": "North Milwaukee Avenue", "city": "Chicago", "postcode": "60622",
                 "country_code": "us"}, "extratags": {}},
    {"category": "shop", "type": "music", "name": "Far Away Records", "lat": "42.2", "lon": "-87.6770",
     "address": {}, "extratags": {}},                                # inside the square, outside the circle
    {"category": "amenity", "type": "theatre", "name": "Not a shop", "lat": "41.909", "lon": "-87.677"},
]


def test_nominatim_when_overpass_is_down(monkeypatch):
    monkeypatch.setattr(watcher.session, "post", lambda url, data=None, timeout=None: Resp(502))
    monkeypatch.setattr(watcher.session, "get", lambda url, params=None, timeout=None: Resp(200, NOMINATIM))
    monkeypatch.setattr(areas, "sleep", lambda s: None)
    monkeypatch.setattr(areas, "log", lambda m: None)
    shops = areas.find_shops(41.9088, -87.6776, 2)
    assert [(s["name"], s["address"], s["country"]) for s in shops] == \
        [("Shuga Records", "1272 North Milwaukee Avenue, 60622 Chicago", "US")]


def test_all_map_servers_busy_keeps_the_request_for_later(monkeypatch):
    monkeypatch.setattr(watcher.session, "post", lambda url, data=None, timeout=None: Resp(504))
    monkeypatch.setattr(watcher.session, "get", lambda url, params=None, timeout=None: Resp(503))
    monkeypatch.setattr(areas, "sleep", lambda s: None)
    monkeypatch.setattr(areas, "log", lambda m: None)
    with pytest.raises(areas.MapServersBusy):
        areas.find_shops(*PARIS, 1.5)
    req = {"id": "e" * 16, "lat": 40.7, "lon": -74.0, "radius_km": 25, "user": "me", "status": "queued"}
    cf = FakeCF({"area:x": dict(req)})
    con = db.connect(":memory:")
    assert areas.process_requests(con, {}, cf, now=T0) == []
    assert cf.kv["area:x"]["status"] == "queued" and cf.kv["area:x"]["tries"] == 1
    areas.process_requests(con, {}, cf, now=T0)
    areas.process_requests(con, {}, cf, now=T0)
    assert cf.kv["area:x"]["status"] == "failed"          # gives up after 3 runs


def test_overpass_timeout_remark_is_not_an_empty_area(monkeypatch):
    """Overpass answers 200 with a 'runtime error' remark when a query runs out of time."""
    timed_out = {"elements": [], "remark": 'runtime error: Query timed out in "query" at line 3 after 171 seconds.'}
    monkeypatch.setattr(watcher.session, "post", lambda url, data=None, timeout=None: Resp(200, timed_out))
    monkeypatch.setattr(watcher.session, "get", lambda url, params=None, timeout=None: Resp(200, NOMINATIM))
    monkeypatch.setattr(areas, "sleep", lambda s: None)
    monkeypatch.setattr(areas, "log", lambda m: None)
    assert [s["name"] for s in areas.find_shops(41.9088, -87.6776, 2)] == ["Shuga Records"]   # from Nominatim


def test_zero_shops_is_double_checked_with_nominatim(monkeypatch):
    monkeypatch.setattr(watcher.session, "post", lambda url, data=None, timeout=None: Resp(200, {"elements": []}))
    monkeypatch.setattr(watcher.session, "get", lambda url, params=None, timeout=None: Resp(200, NOMINATIM))
    monkeypatch.setattr(areas, "sleep", lambda s: None)
    monkeypatch.setattr(areas, "log", lambda m: None)
    assert [s["name"] for s in areas.find_shops(41.9088, -87.6776, 2)] == ["Shuga Records"]


def test_shared_discogs_inventory_is_read_once():
    con = db.connect(":memory:")
    db.upsert_store(con, "academy", name="Academy Records", type="discogs", seller="academyrecords",
                    lat=40.73, lon=-73.99, origin="found", enabled=True)
    db.upsert_store(con, "academy-cds", name="Academy Records & CDs", type="discogs", seller="AcademyRecords",
                    lat=40.74, lon=-73.99, origin="found", enabled=True)
    db.upsert_store(con, "other", name="Other", type="discogs", seller="other", lat=40.7, lon=-74, origin="found",
                    enabled=True)
    assert areas.merge_shared_sellers(con) == ["academy-cds"]
    assert db.get_store(con, "academy-cds")["type"] == "none"
    assert "Academy Records" in db.get_store(con, "academy-cds")["notes"]
    assert db.get_store(con, "academy")["type"] == "discogs" and db.get_store(con, "other")["type"] == "discogs"
    assert areas.merge_shared_sellers(con) == []


def test_city_short_name_guess():
    assert "roughtradenyc" in areas.seller_guesses("Rough Trade", "New York")


def test_area_is_named_after_its_shops_city(monkeypatch):
    shops = areas.shops_from_overpass(OVERPASS, *PARIS)
    discover_setup(monkeypatch, shops)
    con = db.connect(":memory:")
    res = areas.discover(con, *PARIS, 1.5, {}, label="Weehawken", now=T0)
    assert res["label"] == shops[0]["city"]


LOOKS_TEST = r"""
const mod = await import(process.argv[2]);
const kv = new Map();   // key -> [value, metadata]
const dispatched = [];
globalThis.fetch = async (url) => { dispatched.push(url); return new Response(null, { status: 204 }); };
const env = { GITHUB_TOKEN: "tok", GITHUB_REPO: "me/vinyl-watch",
              SUBS: { get: async (k) => (kv.get(k) || [null])[0],
                      put: async (k, v, o) => kv.set(k, [v, (o || {}).metadata]),
                      list: async ({ prefix }) => ({ keys: [...kv].filter(([k]) => k.startsWith(prefix))
                                                         .map(([name, [, metadata]]) => ({ name, metadata })) }) } };
const post = async (b) => { const r = await mod.onRequestPost({ request: new Request("https://x.dev/api/looks",
  { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) }), env });
  return [r.status, await r.json()]; };
kv.set("member:me", [JSON.stringify({ user: "Me", token: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" })]);
const K = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const out = {};
out.stranger = (await post({ user: "nobody", key: K, lat: 40.74, lon: -73.98, radius_km: 5 }))[0];
out.wrongKey = (await post({ user: "me", key: "b".repeat(32), lat: 40.74, lon: -73.98, radius_km: 5 }))[0];
out.nyc = (await post({ user: "Me", key: K, lat: 40.74, lon: -73.98, radius_km: 5 }))[1];
out.nycAgain = (await post({ user: "me", key: K, lat: 40.75, lon: -73.99, radius_km: 5 }))[1];
out.mtl = (await post({ user: "me", key: K, lat: 45.52, lon: -73.58, radius_km: 5 }))[1];
out.keys = [...kv.keys()].filter((k) => k.startsWith("look:")).sort();
for (let i = 0; i < 6; i++) await post({ user: "me", key: K, lat: 10 + i, lon: 10, radius_km: 5 });
out.dispatches = dispatched.length;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_looks_function(tmp_path):
    mod = tmp_path / "looks.mjs"
    shutil.copy(os.path.join(ROOT, "functions", "api", "looks.js"), mod)
    t = tmp_path / "t.mjs"
    t.write_text(LOOKS_TEST)
    out = json.loads(subprocess.run([NODE, str(t), mod.as_uri()], capture_output=True, text=True, check=True).stdout)
    assert out["stranger"] == 403 and out["wrongKey"] == 403
    assert out["nyc"] == {"ok": True, "new_place": True, "started": True}      # a new place: a run starts
    assert out["nycAgain"] == {"ok": True, "new_place": False, "started": False}
    assert out["mtl"]["new_place"] and out["mtl"]["started"]
    assert out["keys"] == ["look:me:40.7,-74.0", "look:me:40.8,-74.0", "look:me:45.5,-73.6"]   # ~10 km cells
    assert out["dispatches"] == 6                                              # at most 6 runs a day


def test_looked_places_reads_kv(monkeypatch):
    cf = FakeCF({"look:me:40.7,-74.0": {"lat": 40.74, "lon": -73.98, "radius_km": 5, "at": "x"},
                 "area:abc": {"lat": 1, "lon": 1, "radius_km": 1}})
    assert areas.looked_places(cf) == [{"lat": 40.74, "lon": -73.98, "radius_km": 5.0}]
    assert areas.in_places({"lat": 40.70, "lon": -73.95}, areas.looked_places(cf))
    assert not areas.in_places({"lat": 45.52, "lon": -73.58}, areas.looked_places(cf))


JOIN_TEST = r"""
const mod = await import(process.argv[2]);
const kv = new Map();
const calls = [];
globalThis.fetch = async (url, opts) => {
  calls.push(String(url));
  if (String(url).includes("api.github.com")) return new Response(null, { status: 204 });
  if (url.endsWith("/users/nosuchuser")) return new Response("{}", { status: 404 });
  if (url.includes("/users/PrivateGuy/wants")) return new Response("{}", { status: 403 });
  const m = /\/users\/([^/?]+)$/.exec(url);
  if (m) return new Response(JSON.stringify({ username: m[1] === "marie_dj" ? "Marie_DJ" : m[1] }));
  return new Response(JSON.stringify({ wants: [] }));
};
const env = { GITHUB_TOKEN: "tok", GITHUB_REPO: "me/vinyl-watch",
              SUBS: { get: async (k) => kv.get(k) ?? null, put: async (k, v) => kv.set(k, v),
                      list: async ({ prefix }) => ({ keys: [...kv.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })) }) } };
const OWNER = "o".repeat(0) + "c".repeat(32);
kv.set("member:boss", JSON.stringify({ user: "Boss", token: OWNER, admin: true }));
const req = (method, body, q = "") => new Request("https://x.dev/api/join" + q,
  method === "GET" ? undefined : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const post = async (b) => { const r = await mod.onRequestPost({ request: req("POST", b), env }); return [r.status, await r.json()]; };
const get = async (q) => { const r = await mod.onRequestGet({ request: req("GET", null, "?" + q), env }); return [r.status, await r.json()]; };
const out = {};
out.noSuch = (await post({ user: "nosuchuser" }))[0];
out.private = (await post({ user: "PrivateGuy" }))[1].error.includes("private");
const [s1, j1] = await post({ user: "marie_dj", note: "Marie <from> work" });
out.ask = [s1, j1.status, j1.user, /^[a-f0-9]{32}$/.test(j1.claim)];
out.askNotified = calls.filter((c) => c.includes("api.github.com")).length;
out.stored = JSON.parse(kv.get("join:marie_dj")).note;
out.pending = (await get(`user=marie_dj&claim=${j1.claim}`))[1].status;
out.wrongClaim = (await get(`user=marie_dj&claim=${"d".repeat(32)}`))[1].status;
out.notOwner = (await post({ user: "marie_dj", key: "e".repeat(32), action: "accept", target: "marie_dj" }))[0];
const [, me] = await get(`user=boss&key=${OWNER}`);
out.ownerSees = [me.admin, me.requests.map((r) => r.user)];
out.stranger = (await get(`user=boss&key=${"f".repeat(32)}`))[1];
const [sa, ja] = await post({ user: "boss", key: OWNER, action: "accept", target: "marie_dj" });
out.accept = [sa, ja.started];
const [, done] = await get(`user=marie_dj&claim=${j1.claim}`);
out.approved = [done.status, done.user, done.key === JSON.parse(kv.get("member:marie_dj")).token];
out.memberCheck = (await get(`user=marie_dj&key=${done.key}`))[1];
await post({ user: "Spammer" });
await post({ user: "boss", key: OWNER, action: "decline", target: "spammer" });
out.declinedAgain = (await post({ user: "Spammer" }))[0];
for (let i = 0; i < 10; i++) await post({ user: "user" + i });
out.limit = (await post({ user: "another" }))[0];
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_join_function(tmp_path):
    mod = tmp_path / "join.mjs"
    shutil.copy(os.path.join(ROOT, "functions", "api", "join.js"), mod)
    t = tmp_path / "t.mjs"
    t.write_text(JOIN_TEST)
    out = json.loads(subprocess.run([NODE, str(t), mod.as_uri()], capture_output=True, text=True, check=True).stdout)
    assert out["noSuch"] == 400 and out["private"]
    assert out["ask"] == [200, "pending", "Marie_DJ", True]          # Discogs' spelling of the name
    assert out["askNotified"] == 1 and out["stored"] == "Marie  from  work"
    assert out["pending"] == "pending" and out["wrongClaim"] == "unknown"
    assert out["notOwner"] == 403
    assert out["ownerSees"] == [True, ["Marie_DJ"]]
    assert out["stranger"] == {"ok": True, "member": False}
    assert out["accept"] == [200, True]
    assert out["approved"] == ["approved", "Marie_DJ", True]
    assert out["memberCheck"] == {"ok": True, "member": True, "admin": False, "user": "Marie_DJ"}
    assert out["declinedAgain"] == 403
    assert out["limit"] == 429


def test_members_owner_and_join_notifications(monkeypatch):
    import members
    monkeypatch.setenv("DISCOGS_USERNAME", "Boss")
    monkeypatch.setattr(members, "log", lambda m: None)
    cf = FakeCF({"member:marie_dj": {"user": "Marie_DJ", "token": "b" * 32},
                 "join:newbie": {"user": "Newbie", "note": "hi", "status": "pending", "notified": False},
                 "join:old": {"user": "Old", "status": "declined"},
                 "sub:1": {"user": "boss", "subscription": {"endpoint": "e1"}},
                 "sub:2": {"user": "marie_dj", "subscription": {"endpoint": "e2"}}})
    key = members.ensure_owner(cf, "ns", secret="s3cret")
    assert key == members.owner_key("s3cret") and len(key) == 32 and key != members.owner_key("other")
    assert cf.kv["member:boss"] == {"user": "Boss", "token": key, "admin": True, "joined": ""}
    assert members.members(cf, "ns") == {"Marie_DJ": "b" * 32, "Boss": key}
    sent = []
    assert members.notify_joins(cf, sender=lambda sub, msg: sent.append((sub["endpoint"], msg["body"]))) == 1
    assert sent == [("e1", "Newbie would like to join: “hi”. Tap to answer.")]   # only the owner's phone
    assert cf.kv["join:newbie"]["notified"] is True
    assert members.notify_joins(cf, sender=lambda *a: sent.append(a)) == 0      # told once


def test_no_owner_key_without_the_secret(monkeypatch):
    import members
    monkeypatch.delenv("VW_SECRET", raising=False)
    assert members.owner_key() == "" and members.ensure_owner(FakeCF({}), "ns", owner="Boss") is None
