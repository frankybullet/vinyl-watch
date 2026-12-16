"""Tests for the SQLite database layer (db.py). Run: python -m pytest tests"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db


def fresh():
    return db.connect(":memory:")


def test_schema_created_and_versioned():
    con = fresh()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"stores", "catalogue_items", "crawls", "wantlist", "matches"} <= tables
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    db.init(con)   # running again is harmless


def test_file_database_reopens(tmp_path):
    path = tmp_path / "sub" / "v.db"
    con = db.connect(path)
    db.upsert_store(con, "vacarme", name="Le Vacarme", type="shopify", url="https://levacarme.com")
    con.close()
    assert [s["slug"] for s in db.get_stores(db.connect(path))] == ["vacarme"]


def test_upsert_store_updates_only_given_fields():
    con = fresh()
    sid = db.upsert_store(con, "vacarme", name="Le Vacarme", type="shopify",
                          url="https://levacarme.com", collections=["en-rayon"])
    assert db.upsert_store(con, "vacarme", lat=45.53, lon=-73.6) == sid
    s = db.get_stores(con)[0]
    assert s["collections"] == ["en-rayon"] and s["url"] == "https://levacarme.com" and s["lat"] == 45.53
    db.upsert_store(con, "vacarme", enabled=False)
    assert db.get_stores(con) == [] and len(db.get_stores(con, enabled_only=False)) == 1


def test_bad_store_type_rejected():
    con = fresh()
    try:
        db.upsert_store(con, "x", name="X", type="myspace")
    except Exception:
        return
    raise AssertionError("type CHECK constraint did not fire")


def item(key, title, **kw):
    return {"item_key": key, "title": title, "match_text": title, **kw}


def test_catalogue_marks_missing_items_out_of_stock_and_keeps_first_seen():
    con = fresh()
    sid = db.upsert_store(con, "s", name="S", type="shopify", url="https://s.example")
    db.save_catalogue(con, sid, [item("p1", "Gorillaz - Plastic Beach", price_cents=3799),
                                 item("p2", "Madvillain - Madvillainy")], seen_at="2026-01-01T00:00:00+00:00")
    db.save_catalogue(con, sid, [item("p1", "Gorillaz - Plastic Beach", price_cents=3499)],
                      seen_at="2026-01-02T00:00:00+00:00")
    rows = {r["item_key"]: r for r in con.execute("SELECT * FROM catalogue_items")}
    assert rows["p1"]["in_stock"] == 1 and rows["p1"]["price_cents"] == 3499
    assert rows["p1"]["first_seen"].startswith("2026-01-01")
    assert rows["p2"]["in_stock"] == 0
    # Restock: back in stock, still the same row.
    db.save_catalogue(con, sid, [item("p1", "x"), item("p2", "Madvillain - Madvillainy")],
                      seen_at="2026-01-02T00:00:00+00:00")   # same second as before: must still work
    assert {r["item_key"] for r in db.in_stock_items(con)} == {"p1", "p2"}


def test_catalogues_of_different_stores_are_independent():
    con = fresh()
    a = db.upsert_store(con, "a", name="A", type="shopify", url="https://a.example")
    b = db.upsert_store(con, "b", name="B", type="discogs", seller="bseller")
    db.save_catalogue(con, a, [item("p1", "One")])
    db.save_catalogue(con, b, [item("listing-1", "Two", release_id=123)])
    db.save_catalogue(con, a, [])   # A sold out: B untouched
    assert [r["item_key"] for r in db.in_stock_items(con)] == ["listing-1"]
    assert [r["item_key"] for r in db.in_stock_items(con, [a])] == []


def test_crawl_log():
    con = fresh()
    sid = db.upsert_store(con, "a", name="A", type="shopify", url="https://a.example")
    c1 = db.start_crawl(con, sid)
    db.finish_crawl(con, c1, "ok", items_seen=10)
    c2 = db.start_crawl(con, sid)
    db.finish_crawl(con, c2, "busy", error="429")
    assert db.last_good_crawl(con, sid)["id"] == c1


WANTS = [
    {"release_id": 1, "master_id": 10, "artist": "Gorillaz", "title": "Plastic Beach", "vinyl": True},
    {"release_id": 2, "master_id": None, "artist": "Nancy Sinatra, Lee Hazlewood", "title": "Nancy & Lee",
     "vinyl": True},
]


def test_wantlist_replace_and_matches_follow_it():
    con = fresh()
    sid = db.upsert_store(con, "a", name="A", type="shopify", url="https://a.example")
    db.save_catalogue(con, sid, [item("p1", "Gorillaz - Plastic Beach"), item("p2", "Nancy & Lee")])
    ids = {r["item_key"]: r["id"] for r in con.execute("SELECT id, item_key FROM catalogue_items")}
    db.replace_wantlist(con, "me", WANTS)
    w = db.get_wantlist(con, "me")
    assert [x["artists"] for x in w] == [["Gorillaz"], ["Nancy Sinatra", "Lee Hazlewood"]]

    new = db.save_matches(con, "me", [(1, ids["p1"], "title"), (2, ids["p2"], "title")])
    assert len(new) == 2
    assert db.save_matches(con, "me", [(1, ids["p1"], "title"), (2, ids["p2"], "title")]) == []

    # Record 2 removed from the wantlist: its match goes too; other users untouched.
    db.replace_wantlist(con, "friend", WANTS)
    db.save_matches(con, "friend", [(2, ids["p2"], "title")])
    db.replace_wantlist(con, "me", WANTS[:1])
    assert [r["release_id"] for r in con.execute("SELECT * FROM matches WHERE username='me'")] == [1]
    assert con.execute("SELECT COUNT(*) FROM matches WHERE username='friend'").fetchone()[0] == 1


def test_match_disappears_then_counts_as_new_on_restock():
    con = fresh()
    sid = db.upsert_store(con, "a", name="A", type="shopify", url="https://a.example")
    db.save_catalogue(con, sid, [item("p1", "Gorillaz - Plastic Beach")])
    iid = con.execute("SELECT id FROM catalogue_items").fetchone()[0]
    db.replace_wantlist(con, "me", WANTS)
    assert db.save_matches(con, "me", [(1, iid, "title")]) == [(1, iid)]
    assert db.save_matches(con, "me", []) == []
    assert db.save_matches(con, "me", [(1, iid, "title")]) == [(1, iid)]



def test_partial_crawl_only_marks_what_it_knows():
    con = fresh()
    sid = db.upsert_store(con, "s", name="S", type="shopify", url="https://s.example")
    db.save_catalogue(con, sid, [item("a", "A"), item("b", "B"), item("c", "C")],
                      seen_at="2026-01-01T00:00:00+00:00")
    db.save_catalogue(con, sid, [item("a", "A")], complete=False, out_of_stock_keys=["b"],
                      seen_at="2026-01-02T00:00:00+00:00")
    assert {r["item_key"] for r in db.in_stock_items(con)} == {"a", "c"}   # c unread, not sold
    # ...but nobody has seen c for over a week: taken as sold.
    db.save_catalogue(con, sid, [item("a", "A")], complete=False, seen_at="2026-01-09T00:00:00+00:00")
    assert {r["item_key"] for r in db.in_stock_items(con)} == {"a"}


def test_seed_from_yaml(tmp_path):
    y = tmp_path / "stores.yaml"
    y.write_text("""stores:
  - name: Le Vacarme
    type: shopify
    url: https://levacarme.com
    collections: [en-rayon]
    address: 6250 Rue Saint-Hubert
    lat: 45.53
    lon: -73.60
  - name: Beatnick
    slug: beat
    type: discogs
    seller: BeatnickMontreal
    crawl_every_hours: 12
  - name: Closed Shop
    type: shopify
    url: https://off.example
    enabled: false
settings:
  crawl_every_hours: 48
""", encoding="utf-8")
    con = fresh()
    settings, slugs = db.seed_stores(con, y)
    assert slugs == ["le-vacarme", "beat", "closed-shop"] and settings["crawl_every_hours"] == 48
    v = db.get_store(con, "le-vacarme")
    assert v["collections"] == ["en-rayon"] and v["lat"] == 45.53 and v["crawl_every_hours"] == 48
    assert db.get_store(con, "beat")["crawl_every_hours"] == 12
    assert [s["slug"] for s in db.get_stores(con)] == ["beat", "le-vacarme"]
    # A store removed from the file is disabled, not deleted.
    y.write_text(y.read_text(encoding="utf-8").replace("  - name: Beatnick", "  - name: Beatnick2"),
                 encoding="utf-8")
    db.seed_stores(con, y)
    assert db.get_store(con, "beat")["name"] == "Beatnick2"   # same slug: updated
    y.write_text("stores:\n  - name: Le Vacarme\n    type: shopify\n    url: https://levacarme.com\n",
                 encoding="utf-8")
    db.seed_stores(con, y)
    assert db.get_store(con, "beat")["enabled"] == 0


def test_real_stores_yaml_seeds_with_map_positions():
    con = fresh()
    _, slugs = db.seed_stores(con)
    stores = db.get_stores(con)
    assert len(stores) == len(slugs) >= 12
    quebec = lambda s: 45.0 < s["lat"] < 49.0 and -76.0 < s["lon"] < -70.0
    france = lambda s: 48.0 < s["lat"] < 50.0 and 0.5 < s["lon"] < 3.0     # Paris region and Rouen
    for s in stores:
        assert s["address"] and (quebec(s) or france(s)), s["slug"]
        if france(s) and s["type"] == "shopify":
            assert s["currency"] == "EUR", s["slug"]          # Shopify feeds don't say
        if quebec(s):
            assert s["currency"] in (None, "CAD"), s["slug"]


def test_upgrade_from_schema_v1(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA.replace("    complete        INTEGER,          -- 1 if the whole catalogue was read\n", ""))
    old.execute("PRAGMA user_version = 1")
    old.commit()
    old.close()
    con = db.connect(path)
    assert "complete" in {r[1] for r in con.execute("PRAGMA table_info(crawls)")}
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION

if __name__ == "__main__":
    import tempfile, pathlib, inspect
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            if "tmp_path" in inspect.signature(fn).parameters:
                fn(pathlib.Path(tempfile.mkdtemp()))
            else:
                fn()
    print("all db tests pass")
