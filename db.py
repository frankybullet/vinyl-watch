#!/usr/bin/env python3
"""
Vinyl Watch database (SQLite).

Stores are crawled once, centrally, into this database; matching and searching
read only from here, never from the stores.

Run `python db.py` to create or upgrade the database (data/vinyl.db, or the
path in VINYL_DB).
"""

import json
import os
import re
import unicodedata
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent
DEFAULT_PATH = ROOT / "data" / "vinyl.db"

SCHEMA_VERSION = 3

SCHEMA = """
-- Store registry. Seeded from stores.yaml (slug is the stable key).
CREATE TABLE IF NOT EXISTS stores (
    id              INTEGER PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    type            TEXT NOT NULL CHECK (type IN ('discogs','shopify','woocommerce','auto','none')),
    url             TEXT,             -- store website (shop platforms)
    seller          TEXT,             -- Discogs seller name (type = discogs)
    collections     TEXT,             -- JSON list of Shopify collection handles, or NULL
    address         TEXT,
    lat             REAL,
    lon             REAL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    crawl_every_hours REAL NOT NULL DEFAULT 24,
    notes           TEXT,
    currency        TEXT,             -- prices of a Shopify shop (its feed doesn't say); NULL = CAD
    origin          TEXT NOT NULL DEFAULT 'yaml',  -- 'yaml' (stores.yaml) or 'found' (area search)
    area_id         TEXT              -- the area search that found it (origin = 'found')
);

-- Places someone asked to look for stores in, from the app ("Find record stores here").
-- Stores found there are crawled while the area is active, then switched off.
CREATE TABLE IF NOT EXISTS areas (
    id              TEXT PRIMARY KEY,
    label           TEXT,
    lat             REAL NOT NULL,
    lon             REAL NOT NULL,
    radius_km       REAL NOT NULL,
    requested_by    TEXT,
    created_at      TEXT NOT NULL,
    active_until    TEXT NOT NULL,
    shops_found     INTEGER,
    shops_readable  INTEGER
);

-- What each store has (or had) for sale, as of its last crawl.
CREATE TABLE IF NOT EXISTS catalogue_items (
    id              INTEGER PRIMARY KEY,
    store_id        INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    item_key        TEXT NOT NULL,    -- the store's own id: 'listing-123', 'product-456'
    artist          TEXT,
    title           TEXT NOT NULL,
    match_text      TEXT NOT NULL,    -- text the matcher compares against (e.g. title + vendor)
    media_text      TEXT,             -- format/type/tags, used to tell vinyl from CD etc.
    url             TEXT,
    price_cents     INTEGER,          -- NULL if unknown
    currency        TEXT DEFAULT 'CAD',
    condition       TEXT,
    release_id      INTEGER,          -- Discogs release id, when the store sells on Discogs
    in_stock        INTEGER NOT NULL DEFAULT 1,
    first_seen      TEXT NOT NULL,
    last_seen       TEXT NOT NULL,    -- last crawl that saw it
    UNIQUE (store_id, item_key)
);
CREATE INDEX IF NOT EXISTS idx_items_release ON catalogue_items(release_id) WHERE release_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_items_store_stock ON catalogue_items(store_id, in_stock);

-- One row per store crawl, for scheduling (one crawl per store per slot) and diagnosis.
CREATE TABLE IF NOT EXISTS crawls (
    id              INTEGER PRIMARY KEY,
    store_id        INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','error','busy')),
    items_seen      INTEGER,
    complete        INTEGER,          -- 1 if the whole catalogue was read
    error           TEXT
);
CREATE INDEX IF NOT EXISTS idx_crawls_store ON crawls(store_id, started_at);

-- A user's Discogs wantlist, copied from Discogs.
CREATE TABLE IF NOT EXISTS wantlist (
    id              INTEGER PRIMARY KEY,
    username        TEXT NOT NULL,
    release_id      INTEGER NOT NULL,
    master_id       INTEGER,
    artist          TEXT NOT NULL,
    artists         TEXT NOT NULL,    -- JSON list of artist names (cleaned of '(2)', '*')
    title           TEXT NOT NULL,
    vinyl           INTEGER NOT NULL DEFAULT 1,  -- wanted release is a vinyl pressing
    thumb           TEXT,
    synced_at       TEXT NOT NULL,
    UNIQUE (username, release_id)
);

-- Wantlist record <-> catalogue item, computed from the database only.
CREATE TABLE IF NOT EXISTS matches (
    id              INTEGER PRIMARY KEY,
    username        TEXT NOT NULL,
    release_id      INTEGER NOT NULL,
    item_id         INTEGER NOT NULL REFERENCES catalogue_items(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL CHECK (kind IN ('exact','other_pressing','title')),
    first_seen      TEXT NOT NULL,
    last_seen       TEXT NOT NULL,
    notified_at     TEXT,
    UNIQUE (username, release_id, item_id)
);
CREATE INDEX IF NOT EXISTS idx_matches_user ON matches(username);
"""

# Lower is better; used to sort search results after distance.
KIND_RANK = {"exact": 0, "other_pressing": 1, "title": 2}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_path():
    return Path(os.environ.get("VINYL_DB") or DEFAULT_PATH)


def connect(path=None):
    """Open (and create or upgrade) the database. path=':memory:' for tests."""
    path = str(path or db_path())
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        con.execute("PRAGMA journal_mode = WAL")   # readers don't block the crawler
    init(con)
    return con


def init(con):
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"database is from a newer Vinyl Watch (schema {version})")
    with con:
        con.executescript(SCHEMA)
        # Upgrades of databases made by older versions.
        if "complete" not in {r[1] for r in con.execute("PRAGMA table_info(crawls)")}:
            con.execute("ALTER TABLE crawls ADD COLUMN complete INTEGER")   # v1 -> v2
        cols = {r[1] for r in con.execute("PRAGMA table_info(stores)")}      # v2 -> v3
        for col, decl in (("currency", "TEXT"), ("origin", "TEXT NOT NULL DEFAULT 'yaml'"), ("area_id", "TEXT")):
            if col not in cols:
                con.execute(f"ALTER TABLE stores ADD COLUMN {col} {decl}")
        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


# --------------------------------------------------------------------------
# Stores
# --------------------------------------------------------------------------

STORE_FIELDS = ("name", "type", "url", "seller", "collections", "address", "lat", "lon",
                "enabled", "crawl_every_hours", "notes", "currency", "origin", "area_id")


def upsert_store(con, slug, **fields):
    """Insert or update a store by slug; fields not given keep their value. Returns its id."""
    unknown = set(fields) - set(STORE_FIELDS)
    if unknown:
        raise ValueError(f"unknown store fields: {sorted(unknown)}")
    if "collections" in fields and fields["collections"] is not None:
        fields["collections"] = json.dumps(list(fields["collections"]))
    if "enabled" in fields:
        fields["enabled"] = 1 if fields["enabled"] else 0
    with con:
        row = con.execute("SELECT id FROM stores WHERE slug = ?", (slug,)).fetchone()
        if row:
            if fields:
                sets = ", ".join(f"{k} = ?" for k in fields)
                con.execute(f"UPDATE stores SET {sets} WHERE id = ?", (*fields.values(), row["id"]))
            return row["id"]
        cols = ["slug", *fields]
        cur = con.execute(f"INSERT INTO stores ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                          (slug, *fields.values()))
        return cur.lastrowid


def slugify(name):
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def seed_stores(con, yaml_path=None):
    """Make the store registry match stores.yaml (the hand-edited seed file).
    Stores no longer in the file are disabled, not deleted, so their history stays.
    Returns (settings dict from the YAML, list of slugs seeded)."""
    import yaml
    path = Path(yaml_path or ROOT / "stores.yaml")
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = config.get("settings", {}) or {}
    default_every = float(settings.get("crawl_every_hours", 24))
    slugs = []
    for st in config.get("stores", []) or []:
        if not isinstance(st.get("name"), str):
            raise ValueError(f"store name {st.get('name')!r} in {path.name} is not text: put it in quotes")
        slug = st.get("slug") or slugify(st["name"])
        if slug in slugs:
            raise ValueError(f"two stores in {path.name} have the slug {slug!r}; give one a `slug:`")
        slugs.append(slug)
        upsert_store(con, slug, name=st["name"], type=st["type"], url=st.get("url"),
                     seller=st.get("seller"), collections=st.get("collections"),
                     address=st.get("address"), lat=st.get("lat"), lon=st.get("lon"),
                     enabled=st.get("enabled", True) is not False,
                     crawl_every_hours=float(st.get("crawl_every_hours", default_every)),
                     notes=st.get("notes"), currency=st.get("currency"), origin="yaml", area_id=None)
    with con:
        # Only hand-listed stores follow the file; stores found by an area search don't.
        for r in con.execute("SELECT slug FROM stores WHERE origin = 'yaml'").fetchall():
            if r["slug"] not in slugs:
                con.execute("UPDATE stores SET enabled = 0 WHERE slug = ?", (r["slug"],))
    return settings, slugs


def get_store(con, slug):
    r = con.execute("SELECT * FROM stores WHERE slug = ?", (slug,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["collections"] = json.loads(d["collections"]) if d["collections"] else None
    return d


def get_stores(con, enabled_only=True):
    sql = "SELECT * FROM stores" + (" WHERE enabled = 1" if enabled_only else "") + " ORDER BY name"
    out = []
    for r in con.execute(sql):
        d = dict(r)
        d["collections"] = json.loads(d["collections"]) if d["collections"] else None
        out.append(d)
    return out


# --------------------------------------------------------------------------
# Crawls and catalogue items
# --------------------------------------------------------------------------

def start_crawl(con, store_id):
    with con:
        return con.execute("INSERT INTO crawls (store_id, started_at) VALUES (?, ?)",
                           (store_id, now_iso())).lastrowid


def finish_crawl(con, crawl_id, status, items_seen=None, error=None, complete=None):
    with con:
        con.execute("UPDATE crawls SET finished_at = ?, status = ?, items_seen = ?, error = ?, complete = ? "
                    "WHERE id = ?", (now_iso(), status, items_seen, (error or "")[:500] or None,
                                     None if complete is None else int(bool(complete)), crawl_id))


def last_crawl(con, store_id):
    return con.execute("SELECT * FROM crawls WHERE store_id = ? ORDER BY started_at DESC, id DESC LIMIT 1",
                       (store_id,)).fetchone()


def is_due(con, store, now=None, retry_failed_hours=6, slack_hours=1):
    """One crawl per store per slot: due if never crawled, if the last crawl
    succeeded at least crawl_every_hours ago, or if it failed at least
    retry_failed_hours ago. slack_hours lets a daily schedule that fires a few
    minutes early still count."""
    last = last_crawl(con, store["id"])
    if not last:
        return True
    now = now or datetime.now(timezone.utc)
    age_h = (now - datetime.fromisoformat(last["started_at"])).total_seconds() / 3600
    if last["status"] == "running" and age_h < 3:
        return False                       # another crawl is (probably) still going
    wait = store["crawl_every_hours"] if last["status"] == "ok" else min(retry_failed_hours,
                                                                         store["crawl_every_hours"])
    return age_h >= wait - slack_hours


def last_good_crawl(con, store_id):
    return con.execute("SELECT * FROM crawls WHERE store_id = ? AND status = 'ok' "
                       "ORDER BY started_at DESC LIMIT 1", (store_id,)).fetchone()


ITEM_FIELDS = ("artist", "title", "match_text", "media_text", "url", "price_cents", "currency",
               "condition", "release_id")


STALE_DAYS = 7   # an in-stock item no crawl has seen for this long is taken as sold


def save_catalogue(con, store_id, items, seen_at=None, complete=True, out_of_stock_keys=(),
                   stale_days=STALE_DAYS):
    """Record one successful crawl of a store.

    items: in-stock items, dicts with item_key, title, match_text and any of ITEM_FIELDS.
    They are upserted as in stock (an item keeps its first_seen across restocks).
    complete=True: the crawl read the whole catalogue, so this store's items not
    in `items` are marked out of stock. complete=False (cut short, or only some
    products checked): only out_of_stock_keys are marked out of stock, and items
    nobody has seen for stale_days. Never mark unread items as sold."""
    seen_at = seen_at or now_iso()
    rows = []
    for it in items:
        row = {k: it.get(k) for k in ITEM_FIELDS}
        if row["currency"] is None:
            row["currency"] = "CAD"
        rows.append({"store_id": store_id, "item_key": it["item_key"], **row, "seen": seen_at})
    cols = ", ".join(ITEM_FIELDS)
    vals = ", ".join(f":{k}" for k in ITEM_FIELDS)
    updates = ", ".join(f"{k} = excluded.{k}" for k in ITEM_FIELDS)
    with con:
        con.executemany(
            f"INSERT INTO catalogue_items (store_id, item_key, {cols}, in_stock, first_seen, last_seen) "
            f"VALUES (:store_id, :item_key, {vals}, 1, :seen, :seen) "
            f"ON CONFLICT (store_id, item_key) DO UPDATE SET {updates}, in_stock = 1, last_seen = :seen",
            rows)
        keys = {r["item_key"] for r in rows}
        oos = set(out_of_stock_keys) - keys
        stale_before = (datetime.fromisoformat(seen_at) - timedelta(days=stale_days)).isoformat(timespec="seconds")
        gone = [(r[0],) for r in con.execute(
            "SELECT id, item_key, last_seen FROM catalogue_items WHERE store_id = ? AND in_stock = 1", (store_id,))
            if r[1] not in keys and (complete or r[1] in oos or r[2] < stale_before)]
        con.executemany("UPDATE catalogue_items SET in_stock = 0 WHERE id = ?", gone)
    return len(rows)


def in_stock_items(con, store_ids=None):
    sql = "SELECT * FROM catalogue_items WHERE in_stock = 1"
    args = ()
    if store_ids is not None:
        store_ids = list(store_ids)
        sql += f" AND store_id IN ({', '.join('?' * len(store_ids))})"
        args = tuple(store_ids)
    return con.execute(sql, args).fetchall()


# --------------------------------------------------------------------------
# Wantlist and matches
# --------------------------------------------------------------------------

def replace_wantlist(con, username, wants):
    """Make the stored wantlist equal to `wants` (dicts in watcher.load_wantlist's shape:
    release_id, master_id, artist, title, vinyl, thumb, and artists or artist)."""
    synced = now_iso()
    rows = []
    for w in wants:
        artists = w.get("artists") or [a.strip() for a in w["artist"].split(",") if a.strip()]
        rows.append((username, w["release_id"], w.get("master_id"), w["artist"], json.dumps(artists),
                     w["title"], 1 if w.get("vinyl", True) else 0, w.get("thumb"), synced))
    with con:
        con.executemany(
            "INSERT INTO wantlist (username, release_id, master_id, artist, artists, title, vinyl, thumb, synced_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (username, release_id) DO UPDATE SET master_id = excluded.master_id, "
            "artist = excluded.artist, artists = excluded.artists, title = excluded.title, "
            "vinyl = excluded.vinyl, thumb = excluded.thumb, synced_at = excluded.synced_at", rows)
        keep = {r[1] for r in rows}
        gone = [(username, r[0]) for r in con.execute(
            "SELECT release_id FROM wantlist WHERE username = ?", (username,)) if r[0] not in keep]
        con.executemany("DELETE FROM matches WHERE username = ? AND release_id = ?", gone)
        con.executemany("DELETE FROM wantlist WHERE username = ? AND release_id = ?", gone)
    return len(rows)


def get_wantlist(con, username):
    out = []
    for r in con.execute("SELECT * FROM wantlist WHERE username = ? ORDER BY artist, title", (username,)):
        d = dict(r)
        d["artists"] = json.loads(d["artists"])
        out.append(d)
    return out


def save_matches(con, username, found, seen_at=None):
    """found: iterable of (release_id, item_id, kind). Upserts them; matches of this
    user not in `found` are deleted (no longer in stock, or no longer wanted), so a
    restock counts as new again. Returns the list of new (release_id, item_id)."""
    seen_at = seen_at or now_iso()
    found = list(found)
    with con:
        before = {(r["release_id"], r["item_id"])
                  for r in con.execute("SELECT release_id, item_id FROM matches WHERE username = ?", (username,))}
        con.executemany(
            "INSERT INTO matches (username, release_id, item_id, kind, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (username, release_id, item_id) "
            "DO UPDATE SET kind = excluded.kind, last_seen = excluded.last_seen",
            [(username, rid, iid, kind, seen_at, seen_at) for rid, iid, kind in found])
        keep = {(rid, iid) for rid, iid, _ in found}
        con.executemany("DELETE FROM matches WHERE username = ? AND release_id = ? AND item_id = ?",
                        [(username, *k) for k in before - keep])
    return [(rid, iid) for rid, iid, _ in found if (rid, iid) not in before]


if __name__ == "__main__":
    import sys
    con = connect()
    if sys.argv[1:] == ["seed"]:
        _, slugs = seed_stores(con)
        print(f"Seeded {len(slugs)} stores from stores.yaml.")
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("stores", "catalogue_items", "crawls", "wantlist", "matches")}
    print(f"Database ready at {db_path()} (schema v{SCHEMA_VERSION}): {counts}")
