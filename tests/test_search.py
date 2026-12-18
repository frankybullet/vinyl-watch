"""Search and the /api/v2 endpoints. Run: python -m pytest tests"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import db
import matcher
import search

# Three stores along Mont-Royal / Bernard, and one far away in Longueuil.
PLATEAU = (45.5225, -73.5800)
STORES = {
    "near":   ("Near",   "shopify", 45.5231, -73.5810),   # ~0.1 km from PLATEAU
    "mid":    ("Mid",    "discogs", 45.5300, -73.5770),   # ~0.9 km
    "far":    ("Far",    "shopify", 45.5248, -73.6047),   # ~1.9 km
    "across": ("Across", "shopify", 45.5275, -73.5133),   # ~5.2 km (Longueuil)
    "pinonly": ("Pin Only", "none", 45.5226, -73.5801),   # no online stock: map pin only
}


def build(path=":memory:"):
    con = db.connect(path)
    ids = {}
    for slug, (name, typ, lat, lon) in STORES.items():
        ids[slug] = db.upsert_store(con, slug, name=name, type=typ, url=f"https://{slug}.example",
                                    seller=slug if typ == "discogs" else None, lat=lat, lon=lon)
    db.replace_wantlist(con, "me", [
        {"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach", "thumb": "t.jpg"},
        {"release_id": 2, "artist": "Madvillain", "title": "Madvillainy"}])

    def item(key, text, cents, **kw):
        return {"item_key": key, "title": text, "match_text": text, "media_text": "LP",
                "price_cents": cents, **kw}

    db.save_catalogue(con, ids["near"], [item("a", "Madvillain - Madvillainy", 4000),
                                         item("b", "Gorillaz - Plastic Beach", 3000),
                                         item("c", "Gorillaz - Plastic Beach (colour)", None)])
    db.save_catalogue(con, ids["mid"], [item("d", "Gorillaz Plastic Beach", 5000, release_id=1),
                                        item("e", "Gorillaz Plastic Beach", 2000, release_id=7)])
    db.save_catalogue(con, ids["far"], [item("f", "Madvillain - Madvillainy", 1500)])
    db.save_catalogue(con, ids["across"], [item("g", "Madvillain - Madvillainy", 1000)])
    for sid in ids.values():
        db.finish_crawl(con, db.start_crawl(con, sid), "ok", complete=True)
    matcher.match_user(con, "me")
    return con, ids


def keys(out):
    return [(r["store"]["slug"], r["kind"], r["listing"]["price_cents"]) for r in out["results"]]


def test_distance():
    # Montreal to Quebec City is about 233 km.
    assert 225 < search.distance_km(45.5019, -73.5674, 46.8139, -71.2080) < 240
    assert search.distance_km(*PLATEAU, *PLATEAU) == 0


def test_sorted_by_distance_then_quality_then_price():
    con, _ = build()
    out = search.search(con, "me", *PLATEAU)
    assert keys(out) == [
        ("near", "title", 3000), ("near", "title", 4000), ("near", "title", None),
        ("mid", "exact", 5000), ("mid", "other_pressing", 2000),
        ("far", "title", 1500), ("across", "title", 1000)]
    d = [r["store"]["distance_km"] for r in out["results"]]
    assert d == sorted(d)


def test_radius():
    con, _ = build()
    out = search.search(con, "me", *PLATEAU, radius_km=1.0)
    assert {r["store"]["slug"] for r in out["results"]} == {"near", "mid"}
    assert [s["slug"] for s in out["stores"]] == ["near", "mid"]
    assert out["stores"][0]["matches"] == 3 and out["stores"][0]["last_read"]


def test_bbox_search_this_area():
    con, _ = build()
    bbox = (45.52, -73.61, 45.53, -73.60)       # only "far" (Mile End) is inside
    out = search.search(con, "me", bbox=bbox)
    assert [s["slug"] for s in out["stores"]] == ["far"]
    assert keys(out) == [("far", "title", 1500)]
    assert out["center"] == {"lat": pytest.approx(45.525), "lon": pytest.approx(-73.605)}


def test_filters():
    con, _ = build()
    assert {r["kind"] for r in search.search(con, "me", *PLATEAU, kinds={"exact"})["results"]} == {"exact"}
    out = search.search(con, "me", *PLATEAU, store_types={"discogs"})
    assert {r["store"]["slug"] for r in out["results"]} == {"mid"}
    cheap = search.search(con, "me", *PLATEAU, max_price=20)
    assert all(r["listing"]["price_cents"] is None or r["listing"]["price_cents"] <= 2000
               for r in cheap["results"])
    assert ("near", "title", None) in keys(cheap)     # unknown price is kept


def test_sold_items_and_disabled_stores_drop_out():
    con, ids = build()
    db.save_catalogue(con, ids["far"], [])
    db.upsert_store(con, "across", enabled=False)
    out = search.search(con, "me", *PLATEAU)
    assert {r["store"]["slug"] for r in out["results"]} == {"near", "mid"}


def test_radius_needs_centre():
    con, _ = build()
    with pytest.raises(ValueError):
        search.search(con, "me", radius_km=3)


def test_search_never_contacts_a_store(monkeypatch):
    import watcher
    def boom(*a, **k):
        raise AssertionError("search must not make web requests")
    monkeypatch.setattr(watcher, "polite_get", boom)
    con, _ = build()
    assert search.search(con, "me", *PLATEAU)["total"] == 7


# ---------------------------------------------------------------- API

@pytest.fixture
def client(tmp_path):
    path = tmp_path / "t.db"
    build(path)[0].close()
    import app as appmod
    appmod.app.config["VINYL_DB"] = str(path)
    appmod.app.config["TESTING"] = True
    yield appmod.app.test_client()
    appmod.app.config.pop("VINYL_DB")


def test_api_search(client):
    r = client.get("/api/v2/search?user=me&lat=45.5225&lon=-73.58&radius_km=1&kinds=exact,title")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] and [x["kind"] for x in data["results"]] == ["title", "title", "title", "exact"]
    assert data["results"][0]["record"]["thumb"] == "t.jpg"


def test_api_bbox(client):
    data = client.get("/api/v2/search?user=me&bbox=45.52,-73.61,45.53,-73.60").get_json()
    assert [s["slug"] for s in data["stores"]] == ["far"]


@pytest.mark.parametrize("query,code", [
    ("", 400), ("user=me&lat=45.5", 400), ("user=me&lat=abc&lon=1", 400),
    ("user=me&lat=45&lon=-73&radius_km=-2", 400), ("user=me&bbox=1,2,3", 400),
    ("user=me&kinds=bogus", 400), ("user=nobody&lat=45&lon=-73", 404),
    ("user=me&radius_km=3", 400), ("user=bad%20name", 400),
])
def test_api_rejects_bad_input(client, query, code):
    r = client.get("/api/v2/search?" + query)
    assert r.status_code == code and r.get_json()["ok"] is False


def test_api_stores(client):
    data = client.get("/api/v2/stores").get_json()
    assert {s["slug"] for s in data["stores"]} == set(STORES)


def test_api_sync_is_rate_limited(client, monkeypatch):
    import api
    api._last_sync.clear()
    calls = []
    monkeypatch.setattr(matcher, "sync_wantlist", lambda con, u: calls.append(u) or 2)
    assert client.post("/api/v2/wantlist/me/sync").get_json() == {"ok": True, "wantlist_size": 2,
                                                                 "new_matches": 0}
    assert client.post("/api/v2/wantlist/me/sync").status_code == 429
    assert calls == ["me"]


def test_api_config(client, monkeypatch):
    monkeypatch.setenv("DISCOGS_USERNAME", "someone")
    assert client.get("/api/v2/config").get_json()["default_user"] == "someone"


def test_api_geocode_is_cached(client, monkeypatch):
    import api
    api._geo_cache.clear()
    calls = []
    monkeypatch.setattr(api, "_nominatim", lambda q: calls.append(q) or [{"name": "Somewhere", "lat": 45.5, "lon": -73.6}])
    assert client.get("/api/v2/geocode?q=1373 Mont-Royal Est").get_json()["places"][0]["lat"] == 45.5
    client.get("/api/v2/geocode?q=1373  mont-royal est")      # same address, other spacing/case
    assert len(calls) == 1
    assert client.get("/api/v2/geocode?q=ab").status_code == 400


def test_map_page_served(client):
    r = client.get("/map")
    assert r.status_code == 200 and b"Hold the map to search" in r.data


def test_pin_only_stores_are_on_the_map_but_never_searched():
    con, ids = build()
    # even if something were saved for it, a pin-only store is never part of a search
    db.save_catalogue(con, ids["pinonly"], [{"item_key": "z", "title": "Gorillaz - Plastic Beach",
                                             "match_text": "Gorillaz - Plastic Beach", "media_text": "LP"}])
    matcher.match_user(con, "me")
    out = search.search(con, "me", *PLATEAU, radius_km=50)
    assert "pinonly" not in [s["slug"] for s in out["stores"]]
    assert "pinonly" not in [r["store"]["slug"] for r in out["results"]]
    assert "pinonly" not in [s["slug"] for s in search.stores_in_area(con)]
    pins = {s["slug"]: s for s in search.stores_in_area(con, map_list=True)}
    assert pins["pinonly"]["type"] == "none" and "notes" in pins["pinonly"]
    assert set(pins) == set(STORES)


def test_api_store_list_has_pin_only_stores(client):
    slugs = [s["slug"] for s in client.get("/api/v2/stores").get_json()["stores"]]
    assert "pinonly" in slugs
