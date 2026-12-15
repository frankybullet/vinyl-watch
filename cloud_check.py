"""Phase 0 test: can a cloud server read the stores?

Run this ONCE on the free cloud host (and once on your own computer for comparison):
    pip install requests pyyaml
    python phase0/cloud_check.py
It sends only a few polite requests per store (5 seconds apart), prints a table and
writes phase0/report-<hostname>.json. Send me that file or the printed table.
"""
import json, os, socket, sys, time
import requests, yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = "VinylWatchMontreal/1.8 (personal project; phase 0 test)"
PAUSE = 5


def probe(url, params=None, headers=None):
    try:
        r = requests.get(url, params=params, timeout=(10, 30), headers={"User-Agent": UA, **(headers or {})})
        return r.status_code, len(r.content)
    except Exception as e:
        return type(e).__name__, 0
    finally:
        time.sleep(PAUSE)


def main():
    stores = yaml.safe_load(open(os.path.join(ROOT, "stores.yaml"), encoding="utf-8"))["stores"]
    try:
        ip = requests.get("https://api.ipify.org", timeout=10).text
    except Exception:
        ip = "unknown"
    report = {"host": socket.gethostname(), "ip": ip, "when": time.strftime("%Y-%m-%d %H:%M"), "stores": []}
    print(f"Host {report['host']}  IP {ip}\n")
    for s in stores:
        if s.get("enabled") is False:
            continue
        row = {"store": s["name"], "type": s.get("type")}
        if s.get("type") == "discogs":
            row["inventory_api"] = probe(f"https://api.discogs.com/users/{s['seller']}/inventory",
                                         {"per_page": 1, "page": 1})
        else:
            base = s["url"].rstrip("/")
            row["sitemap"] = probe(base + "/sitemap.xml")
            row["products_feed"] = probe(base + "/products.json", {"limit": 1})
            row["search"] = probe(base + "/search/suggest.json",
                                  {"q": "vinyl", "resources[type]": "product", "resources[limit]": 1})
        report["stores"].append(row)
        print(row)
    out = os.path.join(ROOT, "phase0", f"report-{report['host']}.json")
    json.dump(report, open(out, "w", encoding="utf-8"), indent=1)
    print("\nSaved", out)


if __name__ == "__main__":
    main()
