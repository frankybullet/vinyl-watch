"""App notifications (push.py, functions/api/subscribe.js, web/sw.js). No network.
Run: python -m pytest tests"""
import json, os, shutil, subprocess, sys, tomllib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import publish
import push
from test_search import build

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")


def alert(artist, title, store="Aux 33 Tours", price="37.99 $", kind="Title match (check pressing)"):
    return {"store": store, "price": price, "kind": kind, "url": "https://x.example/p",
            "want": {"artist": artist, "title": title, "release_id": 1}}


def test_message_one_and_many():
    one = push.message([alert("Gorillaz", "Plastic Beach")])
    assert one["title"] == "In stock: Gorillaz – Plastic Beach"
    assert one["body"] == "Aux 33 Tours · 37.99 $ · Title match (check pressing)"
    many = push.message([alert("A", str(i)) for i in range(5)])
    assert many["title"] == "5 wantlist records in stock"
    assert many["body"].splitlines()[-1] == "…and 2 more" and len(many["body"].splitlines()) == 4
    assert len(json.dumps(many).encode()) < 3000          # push payloads must stay small


class FakeCF:
    def __init__(self, subs):
        self.subs, self.deleted = dict(subs), []

    def subscriptions(self, ns):
        return list(self.subs.items())

    def delete(self, ns, key):
        self.deleted.append(key)
        self.subs.pop(key)


def test_deliver_to_the_right_user_and_forget_gone_phones(monkeypatch):
    monkeypatch.setattr(push, "log", lambda m: None)
    cf = FakeCF({"sub:1": {"user": "Me", "subscription": {"endpoint": "e1"}},
                 "sub:2": {"user": "me", "subscription": {"endpoint": "e2"}},
                 "sub:3": {"user": "friend", "subscription": {"endpoint": "e3"}}})
    got = []

    def sender(sub, data):
        if sub["endpoint"] == "e2":
            raise push.Gone()
        got.append((sub["endpoint"], data["title"]))
    assert push.deliver(cf, "ns", {"me": {"title": "hi"}}, sender) == (1, 1, 0)
    assert got == [("e1", "hi")] and cf.deleted == ["sub:2"]       # friend had nothing new
    got.clear()
    assert push.deliver(cf, "ns", {"*": {"title": "test"}}, sender) == (2, 0, 0)   # test goes to all


def test_one_failure_does_not_stop_the_others(monkeypatch):
    monkeypatch.setattr(push, "log", lambda m: None)
    cf = FakeCF({"sub:1": {"user": "me", "subscription": {"endpoint": "bad"}},
                 "sub:2": {"user": "me", "subscription": {"endpoint": "ok"}}})

    def sender(sub, data):
        if sub["endpoint"] == "bad":
            raise RuntimeError("push service answered 500")
    assert push.deliver(cf, "ns", {"me": {"title": "x"}}, sender) == (1, 0, 1)
    assert cf.deleted == []


class FakeResp:
    def __init__(self, data=None, text=None, status=200):
        self.status_code, self._data = status, data
        self.text = text if text is not None else json.dumps(data)
        self.content = self.text.encode()
        self.ok = status < 400

    def json(self):
        return self._data

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def request(self, method, url, **kw):
        path = url.split("/accounts/acc", 1)[1]
        self.calls.append((method, path, kw.get("params"), kw.get("json")))
        assert kw["headers"]["Authorization"] == "Bearer tok"
        r = self.routes.get((method, path))
        if callable(r):
            r = r(kw)
        return r or FakeResp({"success": False, "errors": [{"message": "nope"}]}, status=404)


def test_cloudflare_namespace_found_or_created():
    s = FakeSession({("GET", "/storage/kv/namespaces"): FakeResp(
        {"success": True, "result": [{"id": "abc", "title": push.NAMESPACE_TITLE}], "result_info": {"total_pages": 1}})})
    assert push.Cloudflare("tok", "acc", s).namespace() == "abc"
    s = FakeSession({("GET", "/storage/kv/namespaces"): FakeResp({"success": True, "result": [], "result_info": {"total_pages": 1}}),
                     ("POST", "/storage/kv/namespaces"): FakeResp({"success": True, "result": {"id": "new"}})})
    cf = push.Cloudflare("tok", "acc", s)
    assert cf.namespace(create=False) is None
    assert cf.namespace() == "new" and s.calls[-1][3] == {"title": push.NAMESPACE_TITLE}


def test_cloudflare_lists_subscriptions_across_pages():
    pages = iter([
        FakeResp({"success": True, "result": [{"name": "sub:1"}], "result_info": {"cursor": "c2"}}),
        FakeResp({"success": True, "result": [{"name": "sub:2"}], "result_info": {"cursor": ""}}),
    ])
    s = FakeSession({
        ("GET", "/storage/kv/namespaces/ns/keys"): lambda kw: next(pages),
        ("GET", "/storage/kv/namespaces/ns/values/sub:1"): FakeResp(text='{"user": "me"}'),
        ("GET", "/storage/kv/namespaces/ns/values/sub:2"): FakeResp(text='not json'),
    })
    assert push.Cloudflare("tok", "acc", s).subscriptions("ns") == [("sub:1", {"user": "me"})]
    assert [c[2].get("cursor") for c in s.calls if c[1].endswith("/keys")] == [None, "c2"]


def test_cloudflare_error_is_reported():
    with pytest.raises(RuntimeError, match="nope"):
        push.Cloudflare("tok", "acc", FakeSession({})).namespace()


def test_wrangler_toml(tmp_path):
    f = tmp_path / "wrangler.toml"
    push.write_wrangler_toml("abc123", f)
    t = tomllib.loads(f.read_text())
    assert t["name"] == "vinyl-watch" and t["pages_build_output_dir"] == "site"
    assert t["kv_namespaces"] == [{"binding": "SUBS", "id": "abc123"}]
    push.write_wrangler_toml(None, f)
    assert "kv_namespaces" not in tomllib.loads(f.read_text())


def test_setup_still_writes_toml_when_cloudflare_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(push, "log", lambda m: None)
    written = []
    monkeypatch.setattr(push, "write_wrangler_toml", lambda ns: written.append(ns))
    assert push.setup(push.Cloudflare("tok", "acc", FakeSession({}))) is None
    assert written == [None]


def test_send_pending_skips_without_secrets(tmp_path, monkeypatch):
    msgs = []
    monkeypatch.setattr(push, "log", msgs.append)
    for k in ("VAPID_PRIVATE_KEY", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"):
        monkeypatch.delenv(k, raising=False)
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"matches": {"me": [alert("A", "B")]}, "areas": []}))
    push.send_pending(f)
    assert "aren't set up" in msgs[-1]
    push.send_pending(tmp_path / "missing.json")
    assert "No new matches" in msgs[-1]


def test_public_key_is_a_p256_point():
    import base64
    k = push.public_key()
    raw = base64.urlsafe_b64decode(k + "=" * (-len(k) % 4))
    assert len(raw) == 65 and raw[0] == 4


def test_export_carries_push_files_and_key(tmp_path):
    con, _ = build()
    publish.export_site(con, tmp_path / "s", ["me"])
    for f in ("sw.js", "icon-192.png", "icon-512.png", "apple-touch-icon.png"):
        assert (tmp_path / "s" / f).exists(), f
    assert json.loads((tmp_path / "s/data/site.json").read_text())["push_public_key"] == push.public_key()
    assert "/sw.js" in (tmp_path / "s/_headers").read_text()


def test_secret_files_are_never_committed():
    out = subprocess.run(["git", "check-ignore", "VAPID_PRIVATE_KEY.txt", "wrangler.toml"], cwd=ROOT,
                         capture_output=True, text=True)
    assert out.stdout.split() == ["VAPID_PRIVATE_KEY.txt", "wrangler.toml"]


SUBSCRIBE_TEST = r"""
const mod = await import(process.argv[2]);
const store = new Map();
const members = new Map([["member:me", JSON.stringify({ user: "Me", token: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" })]]);
const env = { SUBS: { put: async (k, v) => store.set(k, v), delete: async (k) => store.delete(k),
                      get: async (k) => members.get(k) ?? store.get(k) ?? null } };
const KEY = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const req = (method, body) => new Request("https://vinyl-watch.pages.dev/api/subscribe",
  { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const sub = { endpoint: "https://web.push.apple.com/QGx1", keys: { p256dh: "BPlo-_abc", auth: "k9_-x" } };
const out = [];
const post = async (b) => { const r = await mod.onRequestPost({ request: req("POST", b), env }); out.push(r.status); };
await post({ user: "me", key: KEY, subscription: sub });                             // ok
await post({ user: "stranger", key: KEY, subscription: sub });                       // not a member
await post({ user: "me", key: "b".repeat(32), subscription: sub });                  // wrong key
await post({ user: "me", subscription: sub });                                       // no key
await post({ user: "me", key: KEY, subscription: { ...sub, endpoint: "https://evil.example/x" } });  // not a push service
await post({ user: "me", key: KEY, subscription: { ...sub, endpoint: "http://web.push.apple.com/x" } }); // not https
await post({ user: "me; drop", key: KEY, subscription: sub });                                 // bad username
await post({ user: "me", key: KEY, subscription: { endpoint: sub.endpoint, keys: { p256dh: "<b>", auth: "x" } } });
out.push(store.size, JSON.parse([...store.values()][0]).user);
const d = await mod.onRequestDelete({ request: req("DELETE", { endpoint: sub.endpoint }), env });
out.push(d.status, store.size);
const noKV = await mod.onRequestPost({ request: req("POST", { user: "me", subscription: sub }), env: {} });
out.push(noKV.status);
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_subscribe_function(tmp_path):
    mod = tmp_path / "subscribe.mjs"
    shutil.copy(os.path.join(ROOT, "functions", "api", "subscribe.js"), mod)
    t = tmp_path / "t.mjs"
    t.write_text(SUBSCRIBE_TEST)
    out = subprocess.run([NODE, str(t), mod.as_uri()], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == [200, 403, 403, 403, 400, 400, 400, 400, 1, "me", 200, 0, 503]


def test_daily_queues_new_matches_per_user(tmp_path, monkeypatch):
    import crawler, db, matcher, watcher
    con, ids = build()
    db.replace_wantlist(con, "friend", [{"release_id": 2, "artist": "Madvillain", "title": "Madvillainy"}])
    matcher.match_all(con)
    monkeypatch.setenv("DISCOGS_USERNAME", "me")
    f = tmp_path / "users.yaml"
    f.write_text("users: [friend]\n")
    monkeypatch.setattr(publish, "USERS_FILE", f)
    monkeypatch.setattr(matcher, "sync_wantlist", lambda c, u: 1)
    monkeypatch.setattr(watcher, "log", lambda m: None)
    monkeypatch.setattr(publish, "log", lambda m: None)
    monkeypatch.setattr(publish, "notify", lambda new, errors=(): None)

    def fake_crawl(c, settings, only=None, force=False, places=None):   # a new Madvillainy copy appears at "far"
        db.save_catalogue(c, ids["far"], [
            {"item_key": "f", "title": "Madvillain - Madvillainy", "match_text": "Madvillain - Madvillainy",
             "media_text": "LP", "price_cents": 1500},
            {"item_key": "f2", "title": "Madvillain - Madvillainy", "match_text": "Madvillain - Madvillainy",
             "media_text": "LP", "price_cents": 2000}])
        return {"far": "ok"}
    monkeypatch.setattr(crawler, "crawl", fake_crawl)
    queue = tmp_path / "pending.json"
    publish.daily(con, {}, tmp_path / "site", push_file=queue)
    pending = json.loads(queue.read_text())["matches"]
    assert set(pending) == {"me", "friend"}
    assert [a["price"] for a in pending["friend"]] == ["20.00 $"]
