"""Matching from the database (matcher.py). Run: python -m pytest tests"""
import os, sys, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db
import matcher
import watcher
from test_matching import CASES


def setup():
    con = db.connect(":memory:")
    shop = db.upsert_store(con, "shop", name="Shop", type="shopify", url="https://s.example")
    disc = db.upsert_store(con, "disc", name="Disc", type="discogs", seller="disc")
    return con, shop, disc


def it(key, text, media="Vinyl LP", **kw):
    return {"item_key": key, "title": text, "match_text": text, "media_text": media, **kw}


def kinds(con, user="me"):
    return {(r["release_id"], r["item_key"], r["kind"]) for r in con.execute(
        "SELECT m.release_id, i.item_key, m.kind FROM matches m JOIN catalogue_items i ON i.id = m.item_id "
        "WHERE m.username = ?", (user,))}


def test_exact_other_and_title_kinds():
    con, shop, disc = setup()
    db.replace_wantlist(con, "me", [{"release_id": 111, "artist": "Gorillaz", "title": "Plastic Beach"}])
    db.save_catalogue(con, disc, [it("listing-1", "Gorillaz Plastic Beach", release_id=111),
                                  it("listing-2", "Gorillaz Plastic Beach", release_id=999)])
    db.save_catalogue(con, shop, [it("product-1", "Plastic Beach (2LP) Gorillaz")])
    new = matcher.match_user(con, "me")
    assert len(new) == 3
    assert kinds(con) == {(111, "listing-1", "exact"), (111, "listing-2", "other_pressing"),
                          (111, "product-1", "title")}


def test_other_pressings_can_be_turned_off():
    con, shop, disc = setup()
    db.replace_wantlist(con, "me", [{"release_id": 111, "artist": "Gorillaz", "title": "Plastic Beach"}])
    db.save_catalogue(con, disc, [it("listing-2", "Gorillaz Plastic Beach", release_id=999)])
    matcher.match_user(con, "me", {"match_other_pressings": False})
    assert kinds(con) == set()


def test_precision_guards_hold_through_the_database():
    """Every regression case of test_matching.py, run through the database path."""
    con, shop, _ = setup()
    wants = [{"release_id": n, "artist": a, "title": t} for n, (a, t, _, _, _) in enumerate(CASES)]
    db.replace_wantlist(con, "me", wants)
    db.save_catalogue(con, shop, [it(f"p{n}", text) for n, (_, _, text, _, _) in enumerate(CASES)])
    matcher.match_user(con, "me")
    got = {(rid, key) for rid, key, _ in kinds(con)}
    for n, (a, t, text, expected, why) in enumerate(CASES):
        assert ((n, f"p{n}") in got) == expected, f"{a} - {t} vs {text}: {why}"


def test_vinyl_want_skips_cd_listing():
    con, shop, _ = setup()
    db.replace_wantlist(con, "me", [{"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach", "vinyl": True}])
    db.save_catalogue(con, shop, [it("p1", "Gorillaz - Plastic Beach", media="CD")])
    matcher.match_user(con, "me")
    assert kinds(con) == set()


def test_out_of_stock_and_disabled_stores_are_not_matched():
    con, shop, disc = setup()
    db.replace_wantlist(con, "me", [{"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach"}])
    db.save_catalogue(con, shop, [it("p1", "Gorillaz - Plastic Beach")])
    db.save_catalogue(con, shop, [])                     # sold
    db.save_catalogue(con, disc, [it("l1", "Gorillaz Plastic Beach", release_id=1)])
    db.upsert_store(con, "disc", enabled=False)
    matcher.match_user(con, "me")
    assert kinds(con) == set()


def test_users_are_independent():
    con, shop, _ = setup()
    db.replace_wantlist(con, "me", [{"release_id": 1, "artist": "Gorillaz", "title": "Plastic Beach"}])
    db.replace_wantlist(con, "friend", [{"release_id": 2, "artist": "Madvillain", "title": "Madvillainy"}])
    db.save_catalogue(con, shop, [it("p1", "Gorillaz - Plastic Beach"), it("p2", "Madvillain - Madvillainy")])
    res = matcher.match_all(con)
    assert {u: len(n) for u, n in res.items()} == {"me": 1, "friend": 1}
    assert kinds(con, "friend") == {(2, "p2", "title")}


def test_index_finds_the_same_as_comparing_everything():
    """The word index must never hide a match that brute force finds."""
    rnd = random.Random(7)
    words = "blue love night beach plastic moon city sun the of a ii vol again gorillaz madvillain".split()
    wants = []
    for n in range(60):
        a, t = " ".join(rnd.sample(words, 1)), " ".join(rnd.sample(words, rnd.randint(1, 3)))
        wants.append({"release_id": n, "artist": a, "title": t, "artists": [a], "vinyl": 1,
                      "master_id": None, "thumb": None})
    items = []
    for n in range(400):
        txt = " ".join(rnd.choice(words) for _ in range(rnd.randint(2, 6)))
        items.append({"id": n, "match_text": txt, "media_text": "LP",
                      "release_id": rnd.choice([None, None, rnd.randint(0, 80)])})
    ws = [matcher.want_from_row(w) for w in wants]
    fast = set(matcher.compute_matches(ws, items))
    by_release = {}
    for w in ws:
        by_release.setdefault(w["release_id"], []).append(w)
    slow = {(w["release_id"], i["id"], k) for i in items for w, k in watcher.match_item(i, ws, by_release)}
    assert fast == slow and fast
