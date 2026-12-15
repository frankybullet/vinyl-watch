# Vinyl Watch — Montreal

Personal project: find records from a Discogs wantlist in stock at Montreal
record stores. For the owner first, maybe friends later. Free hosting only.

The owner is a GitHub beginner: say in plain words when it's a good moment to
commit, and what to type.

## Where it's going

A small map-first app, modelled on Communauto: a map with store pins, a
"search this area" button, and a sliding options sheet with checkboxes.

End goal (Phase 2): a phone-friendly web page (installable to the home screen)
where the user locates themselves (browser geolocation) or picks a place by
hand, sets a radius, enters a Discogs username, and sees which wantlist
records are in stock at stores within that radius. Results come from the
database (as fresh as the last crawl, shown per store), never from a live
scan of the stores. Phase 1 builds the engine: registry, crawler, search API.

**Key design:** each store is crawled once, centrally, on a schedule, into a
SQLite database. Matching and searching read only from the database, never
from the stores. Adding users must not add requests to stores.

## Files

| Path | What it is |
|---|---|
| `watcher.py` | Current per-user checker. Holds the matching (`norm`, `text_match`, `is_vinyl_text`), polite HTTP (`polite_get`), and the store adapters: Discogs seller inventory, Shopify (products.json feed → sitemap → search-suggest fallbacks), WooCommerce Store API, auto-detect. |
| `app.py` + `web/index.html` | Current local Flask UI on http://localhost:5050. |
| `db.py` | SQLite database: schema and read/write helpers. |
| `stores.yaml` | Store list. Becomes the **seed file** for the store registry in the database (keep editing it by hand). |
| `tests/` | `test_matching.py` (regression cases for false matches; must keep passing) and tests for the newer parts. |
| `phase0/` | One-off probe of which store endpoints answer from a cloud IP. |
| `.github/workflows/vinyl-watch.yml` | Old twice-daily cloud run of `watcher.py`. |
| `VERSION` | App version. Bump it when behaviour changes. |

Local-only, never committed: `settings.json` (holds a token), `data/*.db`,
`state.json`, `.venv/`, `__pycache__/`.

## Rules

**Secrets.** `DISCOGS_TOKEN` and `DISCOGS_USERNAME` come from the environment.
Never print, log, or commit the token, and never put it in a URL.

**Be polite to stores.**
- Honest user agent naming the project (`USER_AGENT` in `watcher.py`).
  Browser-like headers exist only as an opt-in for Shopify's bot filter
  (`BROWSER_MODE`); don't make it the default.
- A few seconds between requests to the same site (`DEFAULT_GAP`, 4 s;
  Discogs API 1.5 s and its 60/min limit).
- Back off on 429/420/430 and 5xx, honour `Retry-After`, slow down for the rest
  of the run; give up on a store for this run rather than hammer it.
- One crawl per store per schedule slot, centrally. Never crawl on a user's
  request or search.

**Matching: precision over recall.** A missed record is better than a false
alert. Keep the guards in `text_match`: self-titled and one-word titles
(only edition/format words may remain), sequels (`Pt`, `Vol`, `II`, `Again`),
other versions (instrumentals, tribute, karaoke, remixes), compilations need a
specific title, vinyl-only wants skip CD/cassette listings. Every false match
found becomes a case in `tests/test_matching.py`.

**Versioning.** Bump `VERSION` when behaviour changes (not for docs/tests).

**New stores.** Extra Montreal stores that sell online may be found and tested
without asking, but list every one added in the reply.

## Running things

```bash
pip install -r requirements.txt          # requests, PyYAML, Flask
pip install pytest                        # for tests
python -m pytest tests                    # or: python tests/test_matching.py
python app.py                             # local UI on :5050
python watcher.py                         # one full check (needs the env vars)
python db.py                              # create/upgrade the database (data/vinyl.db)
```

The database path defaults to `data/vinyl.db`; override with `VINYL_DB`.
Python 3.10+ (developed on 3.14); SQLite comes with Python.
