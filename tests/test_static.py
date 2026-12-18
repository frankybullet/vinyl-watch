"""The published static site (publish.py) and the in-browser search (web/vwsearch.js).
Run: python -m pytest tests"""
import json, os, shutil, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
import yaml

import db
import publish
import search
from test_search import PLATEAU, build

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")


def test_export_site(tmp_path):
    con, _ = build()
    db.replace_wantlist(con, "nobody-matched", [{"release_id": 9, "artist": "X", "title": "Nothing"}])
    out = tmp_path / "site"
    published = publish.export_site(con, out, ["me", "nobody-matched", "unknown"])
    assert published == ["me", "nobody-matched"]          # unknown has no wantlist: skipped
    for f in ("index.html", "vwsearch.js", "manifest.webmanifest", "icon.svg", "_headers",
              "data/site.json", "data/stores.json", "data/u/me.json"):
        assert (out / f).exists(), f
    site = json.loads((out / "data/site.json").read_text())
    assert "users" not in site and "default_user" not in site and site["members_only"]   # no member list
    me = json.loads((out / "data/u/me.json").read_text())
    assert me["wantlist_size"] == 2 and len(me["matches"]) == 7
    assert {"store", "kind", "record", "listing"} <= set(me["matches"][0])
    assert json.loads((out / "data/u/nobody-matched.json").read_text())["matches"] == []
    stores = json.loads((out / "data/stores.json").read_text())
    assert {s["slug"] for s in stores} == {"near", "mid", "far", "across", "pinonly"} and all("id" not in s for s in stores)


def test_export_leaves_out_sold_items_and_disabled_stores(tmp_path):
    con, ids = build()
    db.save_catalogue(con, ids["far"], [])
    db.upsert_store(con, "across", enabled=False)
    publish.export_site(con, tmp_path / "s", ["me"])
    me = json.loads((tmp_path / "s/data/u/me.json").read_text())
    assert {m["store"] for m in me["matches"]} == {"near", "mid"}


def test_site_users(tmp_path, monkeypatch):
    f = tmp_path / "users.yaml"
    f.write_text("users:\n  - Friend\n  - Me\n")
    monkeypatch.setenv("DISCOGS_USERNAME", "me")
    assert publish.site_users(f) == ["Friend", "Me"]          # owner already listed (any case)
    monkeypatch.setenv("DISCOGS_USERNAME", "owner")
    assert publish.site_users(f) == ["owner", "Friend", "Me"]
    assert isinstance(yaml.safe_load(open(os.path.join(ROOT, "users.yaml")))["users"], list)


OPTION_SETS = [
    {},
    {"lat": PLATEAU[0], "lon": PLATEAU[1]},
    {"lat": PLATEAU[0], "lon": PLATEAU[1], "radiusKm": 1.0},
    {"lat": PLATEAU[0], "lon": PLATEAU[1], "radiusKm": 3.0, "kinds": ["exact", "title"]},
    {"lat": PLATEAU[0], "lon": PLATEAU[1], "types": ["discogs"]},
    {"lat": PLATEAU[0], "lon": PLATEAU[1], "maxPrice": 20},
    {"bbox": [45.52, -73.61, 45.53, -73.60]},
    {"bbox": [45.50, -73.62, 45.54, -73.50], "lat": 45.5275, "lon": -73.5133},
]


def py_search(con, o):
    return search.search(con, "me", o.get("lat"), o.get("lon"), o.get("radiusKm"),
                         tuple(o["bbox"]) if "bbox" in o else None,
                         set(o["kinds"]) if "kinds" in o else None,
                         set(o["types"]) if "types" in o else None, o.get("maxPrice"))


def summary(res):
    return {
        "stores": [(s["slug"], s["distance_km"], s["matches"]) for s in res["stores"]],
        "results": [(r["store"]["slug"], r["kind"], r["listing"]["price_cents"], r["record"]["release_id"],
                     r["store"]["distance_km"]) for r in res["results"]],
        "total": res["total"],
    }


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_browser_search_agrees_with_python(tmp_path):
    con, _ = build()
    publish.export_site(con, tmp_path / "site", ["me"])
    stores = json.loads((tmp_path / "site/data/stores.json").read_text())
    matches = json.loads((tmp_path / "site/data/u/me.json").read_text())["matches"]
    script = tmp_path / "run.js"
    script.write_text(
        "const S = require(process.argv[2]);\n"
        "const [stores, matches, sets] = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
        "console.log(JSON.stringify(sets.map((o) => S.search(stores, matches, o))));\n")
    run = subprocess.run([NODE, str(script), os.path.join(ROOT, "web", "vwsearch.js")],
                         input=json.dumps([stores, matches, OPTION_SETS]), capture_output=True, text=True, check=True)
    js_results = json.loads(run.stdout)
    for o, js in zip(OPTION_SETS, js_results):
        assert summary(js) == summary(py_search(con, o)), o


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_browser_distance():
    out = subprocess.run([NODE, "-e", "const S=require(process.argv[1]);"
                          "console.log(S.distanceKm(45.5019,-73.5674,46.8139,-71.2080))",
                          os.path.join(ROOT, "web", "vwsearch.js")], capture_output=True, text=True, check=True)
    assert float(out.stdout) == pytest.approx(search.distance_km(45.5019, -73.5674, 46.8139, -71.2080))


def test_daily_routine(tmp_path, monkeypatch):
    """Sync -> crawl -> match -> alert only on new matches -> site. No network."""
    import crawler, matcher, watcher
    con, ids = build()
    monkeypatch.setenv("DISCOGS_USERNAME", "me")
    monkeypatch.setattr(publish, "USERS_FILE", tmp_path / "none.yaml")
    synced = []
    monkeypatch.setattr(matcher, "sync_wantlist", lambda c, u: synced.append(u) or 2)
    monkeypatch.setattr(watcher, "log", lambda m: None)
    monkeypatch.setattr(publish, "log", lambda m: None)

    def fake_crawl(c, settings, only=None, force=False, places=None):     # a new copy of Plastic Beach appears
        db.save_catalogue(c, ids["far"], [
            {"item_key": "f", "title": "Madvillain - Madvillainy", "match_text": "Madvillain - Madvillainy",
             "media_text": "LP", "price_cents": 1500},
            {"item_key": "new", "title": "Gorillaz - Plastic Beach", "match_text": "Gorillaz - Plastic Beach",
             "media_text": "LP", "price_cents": 2500, "url": "https://far.example/new"}])
        return {"far": "ok", "across": "busy"}
    monkeypatch.setattr(crawler, "crawl", fake_crawl)
    sent = []
    monkeypatch.setattr(publish, "notify", lambda new, errors=(): sent.append((new, list(errors))))

    res = publish.daily(con, {}, tmp_path / "site")
    assert synced == ["me"] and res["published"] == ["me"]
    (new, errors), = sent
    assert [(m["store"], m["want"]["title"], m["price"]) for m in new] == [("Far", "Plastic Beach", "25.00 $")]
    assert errors == ["across"]
    me = json.loads((tmp_path / "site/data/u/me.json").read_text())
    assert len(me["matches"]) == 8


def test_alerts_use_the_old_senders(monkeypatch):
    import watcher
    calls = []
    monkeypatch.setattr(watcher, "send_ntfy", lambda new: calls.append("ntfy"))
    monkeypatch.setattr(watcher, "send_email", lambda new, errors: calls.append("email"))
    publish.notify([])
    assert calls == []
    publish.notify([{"x": 1}])
    assert calls == ["ntfy", "email"]


def test_workflow_files_parse():
    for name in ("crawl.yml", "vinyl-watch.yml"):
        wf = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", name)))
        assert "jobs" in wf
    crawl = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", "crawl.yml")))
    old = yaml.safe_load(open(os.path.join(ROOT, ".github", "workflows", "vinyl-watch.yml")))
    on_old = old.get("on", old.get(True))
    assert "schedule" not in on_old            # the old checker no longer reads the stores on a timer
    on_new = crawl.get("on", crawl.get(True))
    assert "schedule" in on_new and "workflow_dispatch" in on_new


def test_export_uses_private_keys(tmp_path, monkeypatch):
    """On the real site (VW_SECRET set) results are only at data/u/<key>.json;
    a user without a key isn't published at all."""
    monkeypatch.setenv("VW_SECRET", "s3cret")
    con, _ = build()
    db.replace_wantlist(con, "friend", [{"release_id": 9, "artist": "X", "title": "Nothing"}])
    out = tmp_path / "site"
    published = publish.export_site(con, out, ["me", "friend"], keys={"Me": "a" * 32})
    assert published == ["me"]
    assert sorted(p.name for p in (out / "data/u").iterdir()) == ["a" * 32 + ".json"]
    site = json.loads((out / "data/site.json").read_text())
    assert not {"users", "default_user"} & set(site)


def test_run_log_never_names_users():
    assert publish.who("me", owner="Me") == "the owner"
    assert publish.who("friend", owner="Me") == "a member"
