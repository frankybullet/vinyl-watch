"""Fake store websites for tests: no network, no waiting."""
import json
import requests


class FakeResponse:
    def __init__(self, status=200, data=None, text=None, url=""):
        self.status_code, self._data, self.url = status, data, url
        self.text = text if text is not None else json.dumps(data)
        self.headers = {}
        self.ok = status < 400

    def json(self):
        return self._data if self._data is not None else json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.HTTPError(f"{self.status_code} Error for url: {self.url}")
            err.response = self
            raise err


class FakeWeb:
    """Routes 'url?key=value' (params sorted) or plain 'url' to responses; records calls."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, params=None, headers=None, label=None, max_tries=5):
        key = url
        if params:
            key += "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
        self.calls.append(key)
        for k in (key, url):
            if k in self.routes:
                r = self.routes[k]
                if isinstance(r, Exception):
                    raise r
                return r if isinstance(r, FakeResponse) else FakeResponse(200, r, url=url)
        return FakeResponse(404, {"error": "not found"}, url=url)


def shopify_product(pid, title, vendor="", available=True, price="25.00", ptype="Vinyl", handle=None):
    return {"id": pid, "title": title, "vendor": vendor, "handle": handle or f"p{pid}",
            "product_type": ptype, "tags": [],
            "variants": [{"available": available, "price": price, "title": "Default"}]}


def discogs_listing(lid, rid, artist, title, fmt="LP, Album", price=30.0, currency="CAD"):
    return {"id": lid, "uri": f"https://www.discogs.com/sell/item/{lid}", "condition": "Very Good Plus (VG+)",
            "price": {"value": price, "currency": currency},
            "release": {"id": rid, "artist": artist, "title": title, "format": fmt,
                        "description": f"{artist} - {title} ({fmt})"}}
