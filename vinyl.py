#!/usr/bin/env python3
"""
Vinyl Watch: central crawler, matching and search, from the command line.

  python vinyl.py seed                     copy stores.yaml into the database
  python vinyl.py crawl [--store SLUG] [--force]
                                           read the stores that are due (all of
                                           them on the first run), then re-match
  python vinyl.py sync [USER]              copy a Discogs wantlist into the database
                                           (default: $DISCOGS_USERNAME), then match
  python vinyl.py match [USER]             re-match from the database only
  python vinyl.py search [USER] [--near LAT,LON] [--radius KM] [--kinds exact,title]
  python vinyl.py status                   stores, last crawl, items in stock
  python vinyl.py export [DIR]             write the static map site (default: site/)
  python vinyl.py discover --near LAT,LON --radius KM   find the record shops of an area (OpenStreetMap)
  python vinyl.py probe URL                 can this shop's stock be read? (a few requests)
  python vinyl.py push-setup               create the notifications store, write wrangler.toml
  python vinyl.py push-send [FILE]         send the app notifications queued by `daily`
  python vinyl.py push-test                send a test notification to every subscribed phone
  python vinyl.py joins-notify             tell the owner's phone about new requests to join
  python vinyl.py daily [DIR] [--no-alerts]
                                           what the daily GitHub run does: copy the
                                           wantlists in users.yaml, crawl what's due,
                                           match, alert, write the site

The database is data/vinyl.db (or $VINYL_DB).
"""

import argparse
import os
import sys

import db


def main(argv=None):
    ap = argparse.ArgumentParser(description="Vinyl Watch: crawler, matching and search.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed")
    c = sub.add_parser("crawl")
    c.add_argument("--store", help="only this store (its slug)")
    c.add_argument("--force", action="store_true", help="ignore the schedule")
    for name in ("sync", "match"):
        sub.add_parser(name).add_argument("user", nargs="?")
    s = sub.add_parser("search")
    s.add_argument("user", nargs="?")
    s.add_argument("--near", help="LAT,LON (default: the Plateau, 45.5225,-73.5800)")
    s.add_argument("--radius", type=float, help="km")
    s.add_argument("--kinds", help="exact,other_pressing,title")
    sub.add_parser("status")
    e = sub.add_parser("export")
    e.add_argument("dir", nargs="?", default="site")
    d = sub.add_parser("daily")
    d.add_argument("dir", nargs="?", default="site")
    d.add_argument("--no-alerts", action="store_true")
    d.add_argument("--push-file", default="data/pending_push.json")
    sub.add_parser("push-setup")
    sub.add_parser("joins-notify")
    dv = sub.add_parser("discover")
    dv.add_argument("--near", required=True, help="LAT,LON")
    dv.add_argument("--radius", type=float, default=5)
    dv.add_argument("--label")
    sub.add_parser("probe").add_argument("url")
    sub.add_parser("push-send").add_argument("file", nargs="?", default="data/pending_push.json")
    sub.add_parser("push-test")
    args = ap.parse_args(argv)

    con = db.connect()
    settings, _ = db.seed_stores(con)    # keep the registry in step with stores.yaml
    user = getattr(args, "user", None) or os.environ.get("DISCOGS_USERNAME")

    if args.cmd == "seed":
        print(f"{len(db.get_stores(con))} enabled stores in the database.")
    elif args.cmd == "crawl":
        import crawler, matcher
        res = crawler.crawl(con, settings, only=args.store, force=args.force)
        if res:
            for u, new in matcher.match_all(con, settings).items():
                print(f"{u}: {len(new)} new match(es).")
        bad = [k for k, v in res.items() if v != "ok"]
        if bad:
            print(f"Not read this time: {', '.join(bad)}")
    elif args.cmd == "export":
        import publish
        print(f"Site written to {args.dir}/ for: {', '.join(publish.export_site(con, args.dir, publish.site_users()))}")
    elif args.cmd == "daily":
        import publish
        publish.daily(con, settings, args.dir, alerts=not args.no_alerts, push_file=args.push_file)
    elif args.cmd == "discover":
        import areas
        lat, lon = (float(x) for x in args.near.split(","))
        res = areas.discover(con, lat, lon, args.radius, settings, label=args.label)
        print(f"{res['label']}: {res['found']} shop(s), {res['readable']} readable; new: {', '.join(res['new']) or 'none'}")
        print("They are crawled with the others (python vinyl.py crawl).")
    elif args.cmd == "probe":
        import areas
        print(areas.probe(args.url))
    elif args.cmd == "joins-notify":
        import members
        members.notify_joins()
    elif args.cmd in ("push-setup", "push-send", "push-test"):
        import push
        {"push-setup": push.setup, "push-test": push.send_test,
         "push-send": lambda: push.send_pending(args.file)}[args.cmd]()
    elif args.cmd in ("sync", "match", "search") and not user:
        sys.exit("Give a Discogs username, or set DISCOGS_USERNAME.")
    elif args.cmd == "sync":
        import matcher
        n = matcher.sync_wantlist(con, user)
        new = matcher.match_user(con, user, settings)
        print(f"{n} records in {user}'s wantlist; {len(new)} new match(es).")
    elif args.cmd == "match":
        import matcher
        print(f"{len(matcher.match_user(con, user, settings))} new match(es).")
    elif args.cmd == "search":
        import search
        lat, lon = (float(x) for x in (args.near or "45.5225,-73.5800").split(","))
        kinds = set(args.kinds.split(",")) if args.kinds else None
        out = search.search(con, user, lat, lon, args.radius, kinds=kinds)
        for r in out["results"]:
            st, li, rec = r["store"], r["listing"], r["record"]
            print(f"{st['distance_km']:5.1f} km  {st['name'][:22]:22}  {r['kind']:14}  "
                  f"{li['price']:>10}  {rec['artist']} - {rec['title']}")
        print(f"{out['total']} result(s) in {len(out['stores'])} store(s).")
    elif args.cmd == "status":
        for st in db.get_stores(con, enabled_only=False):
            last = db.last_crawl(con, st["id"])
            n = con.execute("SELECT COUNT(*) FROM catalogue_items WHERE store_id = ? AND in_stock = 1",
                            (st["id"],)).fetchone()[0]
            when = (f"{last['status']} {last['started_at']}" if last else
                    "map pin only (no online stock)" if st["type"] == "none" else "never crawled")
            off = "" if st["enabled"] else "  (disabled)"
            print(f"{st['slug']:22} {st['type']:11} {n:7,} in stock   last: {when}{off}")


if __name__ == "__main__":
    main()
