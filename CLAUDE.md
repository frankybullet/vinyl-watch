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
| `watcher.py` | Shared core + the old per-user checker. Matching (`norm`, `text_match`, `is_vinyl_text`, `match_item`), polite HTTP (`polite_get`), and store readers that return whole catalogues as plain items: `read_discogs_seller`, `read_shopify_feed`, `read_woocommerce`, `shopify_sitemap_products`. The old `check_*` functions wrap these; `check_shopify_search` (one request per want) is old-app only. |
| `crawler.py` | Central crawler: crawls each due store into the database (`crawl`, `crawl_store`). Shopify feed refused → sitemap fallback that checks only products matching someone's wantlist, capped per crawl. Shopify's feed stops at 25,000 products (page 100; page 101 answers 400): the crawl keeps those and checks the rest the same way through the sitemap (partial crawl). No search-box fallback (it scales with users). |
| `matcher.py` | Matches wantlists against in-stock items, database only (word index + `watcher.match_item`). `sync_wantlist` copies a wantlist from Discogs. |
| `search.py` | Area search: centre + radius and/or bbox; sorted by distance, match kind, price. |
| `areas.py`, `functions/api/areas.js` | "Find record stores here" in the app. Only members (username + private key, see `members.py`) may ask; queues the request in KV (`area:<id>`, max 10/day for everyone) and starts `crawl.yml` (fine-grained `GITHUB_TOKEN` Pages secret). The run (`process_requests`) lists the area's record shops on OpenStreetMap (Overpass, then two mirrors, then Nominatim's "music shop" search; if all are down the request stays queued for the next run, up to 3 tries), probes each website once (Discogs link, Shopify, WooCommerce; else guesses a Discogs seller name, kept only if it ships from the area's country with ≥20 listings and a matching location), adds them with `origin='found'` (a found shop that repeats another store's Discogs seller becomes a pin only: `merge_shared_sellers`, so each inventory is read once); they're crawled while an area covers them (`area_active_days`), then disabled (`retire_expired`). Hand-listed stores (`origin='yaml'`) are never touched by this. `vinyl.py discover` / `probe` do it by hand. |
| `functions/api/looks.js` | Where the app is used (owner's choice, 2026-12-17: read only the places being looked at). The page reports its search circle (`noteLook`, after it settles; not the default point) as KV `look:<user>:<~10 km cell>` with the circle in metadata, kept 3 days. A place no current look covers starts `crawl.yml` straight away (max 6/day). The daily run reads only shops inside current looks (`areas.looked_places`, `in_places`; radius + 2 km, at least 5 km) plus this run's store-search circles; every shop if KV can't be read; none if nobody looked anywhere. |
| `api.py` | Flask blueprint at `/api/v2` (search, stores, wantlist sync), registered in `app.py`. |
| `vinyl.py` | Command line: seed, crawl, sync, match, search, status, export, daily. |
| `publish.py` | The daily routine (`daily`: sync users → crawl → match → owner alerts via ntfy/email → export) and the static site export (`export_site`). |
| `web/vwsearch.js` | Area search in the browser for the static site; mirrors `search.py`. `tests/test_static.py` runs it in Node and checks it agrees with Python: change both together. |
| `members.py`, `functions/api/join.js` | Members (owner's choice, 2026-12-17: friends join by themselves, the owner approves each). KV `member:<user>` {user, token, admin?} and `join:<user>` requests. A friend asks in Options (Discogs account must exist, wantlist public); the function starts the workflow's quick `joins` job (`vinyl.py joins-notify`), which notifies the owner's phones (link `#requests`); the owner accepts/declines in Options; accepting starts a normal run. The asking phone collects its key with the `claim` it was given. The owner's key is derived from the `VW_SECRET` secret (`owner_key`; sign-in link `#key=…&user=…`). Each member's results are published only at `data/u/<key>.json`; site.json lists no users; functions accept requests only with a valid key; run logs never name users (`publish.who`). |
| `users.yaml` | Older way to add users by hand (now empty): usernames matched daily besides the owner (`DISCOGS_USERNAME`) and the KV members. |
| `push.py`, `web/sw.js`, `functions/api/subscribe.js` | App notifications (Web Push). The page subscribes via the Pages Function, which stores subscriptions in Cloudflare KV (`vinyl-watch-subscriptions`, bound as `SUBS` through a generated `wrangler.toml`). The daily run queues each user's new matches (`data/pending_push.json`) and `vinyl.py push-send` sends them after publishing (pywebpush, `requirements-push.txt`, CI only). VAPID public key: `push_public_key.txt`; private key: `VAPID_PRIVATE_KEY` secret, never in the repo. iPhone: home-screen app only (iOS 16.4+). |
| `app.py` + `web/index.html` | Old local Flask UI on http://localhost:5050 (reads stores directly). |
| `web/map.html` | Map page at http://localhost:5050/map (Leaflet + OSM tiles, no build step). Reads only `/api/v2`. Bottom sheet on phones, side panel ≥900px. Store text is inserted with textContent only (never innerHTML) and links must be http(s). One search circle: a pin (your position, an address, or dragged) and a distance (the "Within [5] km" box with −/+ under the summary, 0.5–50 km, kept in localStorage). The circle starts around you (geolocation; until then, or without it, the last place picked or Montréal). Press and hold the map (~0.8 s, or right-click) to search from that place (`searchFrom`); the ✕ after "km of the pin" removes the pin. The circle is framed above the sheet/side panel (`visibleBounds`, `fitCircle`). Where the circle holds no known store and no earlier store search covers it (`circleKnown`, using `areas` in site.json), a long-press also sends that circle as an area request (25 km at most); "Look for record stores in this circle" (results card) does it by hand, e.g. to look again. A banner shows its progress. |
| `db.py` | SQLite database: schema (with upgrades via `PRAGMA user_version`), store seeding, crawl schedule (`is_due`), catalogue saving (full vs partial crawls), wantlist, matches. |
| `stores.yaml` | Store list with slug, address, lat/lon: the hand-edited **seed file** for the store registry (re-seeded on every `vinyl.py` command). Stores may carry `currency` (Shopify feeds don't say; default CAD). Stores with `type: none` have no readable online stock: never crawled, never searched, shown as grey "visit in person" pins only. Crawl settings at the bottom. |
| `tests/` | `test_matching.py` (regression cases for false matches; must keep passing), `test_db.py`, `test_crawler.py` (fake websites in `fakes.py`, no network), `test_matcher.py`, `test_search.py` (incl. API). |
| `phase0/` | One-off probe of which store endpoints answer from a cloud IP. |
| `.github/workflows/crawl.yml` | **Daily crawl** (09:00 UTC): restores the database from the `database` release, runs `vinyl.py daily site`, saves the database back, deploys `site/` to Cloudflare Pages (project `vinyl-watch`). |
| `.github/workflows/vinyl-watch.yml` | Old checker; schedule removed (manual only) so stores aren't read twice. |
| `VERSION` | App version. Bump it when behaviour changes. |

Local-only, never committed: `settings.json` (holds a token), `data/*.db`, `site/`,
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
- One crawl per store per schedule slot, centrally (`is_due`, `crawl_every_hours`):
  a user's action may start a run (a store search, or looking at a place that
  isn't being read: owner's choice 2026-12-17), but never makes a store be read
  more than once a day, and searching itself never reads a store.

**Matching: precision over recall.** A missed record is better than a false
alert. Keep the guards in `text_match`: self-titled and one-word titles
(only edition/format words may remain), sequels (`Pt`, `Vol`, `II`, `Again`),
other versions (instrumentals, tribute, karaoke, remixes), compilations need a
specific title, vinyl-only wants skip CD/cassette listings. Every false match
found becomes a case in `tests/test_matching.py`.

**Versioning.** Bump `VERSION` when behaviour changes (not for docs/tests).

**New stores.** Extra Montreal stores that sell online may be found and tested
without asking, but list every one added in the reply.

## Hosting (option A, chosen 2026-12-15)

Static site on Cloudflare Pages, built by the GitHub Actions run (daily at 09:00
UTC, and on demand when someone asks for a new area); no server. The repo is
public (since 2026-12-16), so Actions minutes are free and unlimited; each run
still stops starting crawls after `crawl_budget_minutes` (job timeout 330).
Nothing private may ever be committed: secrets live only in GitHub secrets.
Repository secrets: `DISCOGS_TOKEN`, `DISCOGS_USERNAME`, `VW_SECRET` (encrypts the saved database: the `database` release holds only `vinyl.db.gz.enc`, openssl AES-256 + PBKDF2; also gives the owner's private key), `CLOUDFLARE_API_TOKEN`,
`CLOUDFLARE_ACCOUNT_ID`, `VAPID_PRIVATE_KEY` (app notifications),
`AREA_GITHUB_TOKEN` (area search; the workflow copies it to the Pages secret
`GITHUB_TOKEN`); optional `NTFY_TOPIC`,
`SMTP_*`, `EMAIL_TO`. The local app (`/map`) and the static site share
`web/map.html`: it uses `data/site.json` if present (static mode), else `/api/v2`.
The page also links to Discogs' own marketplace filtered by the country a
seller ships from ("Other sellers on Discogs in …"): Discogs has no city data.

## Running things

```bash
pip install -r requirements.txt          # requests, PyYAML, Flask
pip install pytest                        # for tests
python -m pytest tests                    # or: python tests/test_matching.py
python app.py                             # local UI on :5050, map on :5050/map
python watcher.py                         # one full check (needs the env vars)
python vinyl.py seed                      # stores.yaml -> database (data/vinyl.db)
python vinyl.py sync                      # copy $DISCOGS_USERNAME's wantlist, then match
python vinyl.py crawl                     # crawl the stores that are due, then re-match
python vinyl.py crawl --store le-vacarme --force   # one store, ignoring the schedule
python vinyl.py search --near 45.52,-73.58 --radius 3
python vinyl.py status                    # last crawl and stock per store
python vinyl.py export site               # write the static site to site/ (preview: cd site && python -m http.server)
```

**Crawl semantics.** A failed crawl saves nothing (the previous catalogue
stays). A complete crawl marks unseen items sold; a partial one (Discogs shop
beyond reach, sitemap fallback) only marks what it checked, plus items unseen
for 7 days. Crawls are logged in `crawls`; `is_due` allows one per
`crawl_every_hours` (failed stores retried after `retry_failed_hours`).

The database path defaults to `data/vinyl.db`; override with `VINYL_DB`.
Python 3.10+ (developed on 3.14); SQLite comes with Python.
