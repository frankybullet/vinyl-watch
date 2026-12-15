"""
Matching from the database only: wantlists against in-stock catalogue items.
Never contacts a store. (Syncing a wantlist reads Discogs, not a store.)

Uses watcher.match_item, the same rules as the old checker: exact pressing by
Discogs release id, otherwise artist + title text with the precision guards
(self-titled albums, sequels, instrumentals, vinyl-only wants).
"""

import db
import watcher
from watcher import norm


def want_from_row(w):
    """A wantlist row from the database -> the dict shape text_match expects."""
    artists_n = [norm(a) for a in w["artists"]]
    return {
        "release_id": w["release_id"], "master_id": w["master_id"],
        "artist": w["artist"], "title": w["title"], "title_n": norm(w["title"]),
        "artists_n": artists_n,
        "various": any(a in ("various", "various artists") for a in artists_n),
        "vinyl": bool(w["vinyl"]), "thumb": w["thumb"],
    }


class CatalogueIndex:
    """In-stock items with a word index, so each want is only compared with
    items whose text contains every word of its title (a precondition of
    text_match), instead of with every item of every store."""

    def __init__(self, items):
        self.items = list(items)
        self.by_word = {}
        self.by_release = {}
        for i, it in enumerate(self.items):
            for word in set(norm(it["match_text"]).split()):
                self.by_word.setdefault(word, set()).add(i)
            if it["release_id"] is not None:
                self.by_release.setdefault(it["release_id"], set()).add(i)

    def candidates(self, want):
        words = want["title_n"].split()
        if not words:
            found = set()
        else:
            postings = sorted((self.by_word.get(w, set()) for w in set(words)), key=len)
            found = set(postings[0]).intersection(*postings[1:])
        return found | self.by_release.get(want["release_id"], set())


def compute_matches(wants, items, other_pressings=True):
    """wants: dicts from want_from_row; items: catalogue rows (in stock).
    Returns a list of (release_id, item_id, kind)."""
    index = CatalogueIndex(items)
    per_item = {}
    for w in wants:
        for i in index.candidates(w):
            per_item.setdefault(i, []).append(w)
    by_release = {}
    for w in wants:
        by_release.setdefault(w["release_id"], []).append(w)
    out = set()
    for i, ws in per_item.items():
        it = index.items[i]
        for w, kind in watcher.match_item(dict(it), ws, by_release, other_pressings):
            out.add((w["release_id"], it["id"], kind))
    return sorted(out)


def match_user(con, username, settings=None):
    """Recompute one user's matches from the database. Returns the new ones
    as (release_id, item_id) pairs."""
    settings = settings or {}
    wants = [want_from_row(w) for w in db.get_wantlist(con, username)]
    items = db.in_stock_items(con, [s["id"] for s in db.get_stores(con)])
    found = compute_matches(wants, items, settings.get("match_other_pressings", True))
    return db.save_matches(con, username, found)


def match_all(con, settings=None):
    users = [r[0] for r in con.execute("SELECT DISTINCT username FROM wantlist")]
    return {u: match_user(con, u, settings) for u in users}


def sync_wantlist(con, username):
    """Copy a user's wantlist from Discogs into the database. Returns its size."""
    wants = watcher.load_wantlist(username)
    return db.replace_wantlist(con, username, wants)
