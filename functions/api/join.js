/*
 * Cloudflare Pages Function: /api/join  (friends ask to join; the owner decides)
 *
 *   POST {user, note?}                      -> ask to join; returns a `claim` the phone keeps
 *   GET  ?user=…&claim=…                    -> how the request is going; once accepted,
 *                                              the member's private key
 *   GET  ?user=…&key=…                      -> who this key is ({member, admin}); for the
 *                                              owner, also the requests waiting
 *   POST {user, key, action, target}        -> the owner accepts or declines `target`
 *
 * Records live in the KV store bound as SUBS (see members.py): member:<user>
 * and join:<user>. A new request starts the workflow's quick "joins" task,
 * which notifies the owner's phone; accepting starts a normal run, which
 * copies the new member's wantlist and publishes their results.
 */
const USER = /^[A-Za-z0-9._-]{1,64}$/;
const HEX32 = /^[a-f0-9]{32}$/;
const JOINS_PER_DAY = 10;      // new requests a day, for everyone together

const json = (data, status = 200) => new Response(JSON.stringify(data), {
  status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
const bad = (error, status = 400) => json({ ok: false, error }, status);
const hex = (n) => [...crypto.getRandomValues(new Uint8Array(n))].map((x) => x.toString(16).padStart(2, "0")).join("");

async function getJson(env, key) {
  const raw = await env.SUBS.get(key);
  if (!raw) return null;
  try { return JSON.parse(raw); } catch { return null; }
}
const putJson = (env, key, value, days) =>
  env.SUBS.put(key, JSON.stringify(value), days ? { expirationTtl: days * 86400 } : undefined);

async function member(env, user, key) {
  if (typeof user !== "string" || !USER.test(user) || typeof key !== "string" || !HEX32.test(key)) return null;
  const m = await getJson(env, "member:" + user.toLowerCase());
  return m && m.token === key ? m : null;
}

async function startWorkflow(env, inputs) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return false;
  const r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/crawl.yml/dispatches`, {
    method: "POST",
    headers: { Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "vinyl-watch-pages" },
    body: JSON.stringify(inputs ? { ref: "main", inputs } : { ref: "main" }),
  }).catch(() => null);
  return !!r && r.status === 204;
}

// The Discogs account must exist and its wantlist must be public (the run copies it).
async function discogsCheck(user) {
  const h = { headers: { "User-Agent": "VinylWatch/1.0 +https://vinyl-watch.pages.dev" } };
  const p = await fetch(`https://api.discogs.com/users/${encodeURIComponent(user)}`, h).catch(() => null);
  if (!p) return { ok: true, user };   // Discogs unreachable: let the owner decide
  if (p.status === 404) return { ok: false, error: "There's no Discogs account with that username." };
  if (!p.ok) return { ok: true, user };
  const name = (await p.json().catch(() => ({}))).username || user;
  const w = await fetch(`https://api.discogs.com/users/${encodeURIComponent(name)}/wants?per_page=1`, h).catch(() => null);
  if (w && (w.status === 401 || w.status === 403)) {
    return { ok: false, error: "Your Discogs wantlist is private: make it public on Discogs (Settings › Privacy), then ask again." };
  }
  return { ok: true, user: name };
}

async function readBody(request) {
  if (Number(request.headers.get("Content-Length") || 0) > 2048) return null;
  try { return await request.json(); } catch { return null; }
}

export async function onRequestPost({ request, env }) {
  if (!env.SUBS) return bad("joining isn't set up on this site yet", 503);
  const b = await readBody(request);
  if (!b) return bad("expected JSON");

  // The owner's answer
  if (b.action) {
    const me = await member(env, b.user, b.key);
    if (!me || !me.admin) return bad("only the owner can do that", 403);
    if (typeof b.target !== "string" || !USER.test(b.target)) return bad("who?");
    const jkey = "join:" + b.target.toLowerCase();
    const req = await getJson(env, jkey);
    if (!req) return bad("no such request", 404);
    if (b.action === "decline") {
      await putJson(env, jkey, { ...req, status: "declined", answered: new Date().toISOString() }, 365);
      return json({ ok: true });
    }
    if (b.action !== "accept") return bad("accept or decline?");
    const mkey = "member:" + b.target.toLowerCase();
    const old = await getJson(env, mkey);
    const token = (old && old.token) || hex(16);   // someone joining again (new phone) keeps their key
    await putJson(env, mkey, { ...(old || {}), user: req.user, token, joined: (old && old.joined) || new Date().toISOString() });
    await putJson(env, jkey, { ...req, status: "approved", token, answered: new Date().toISOString() }, 30);
    const started = await startWorkflow(env, null);   // copy their wantlist, publish their results
    return json({ ok: true, started });
  }

  // A request to join
  const user = typeof b.user === "string" ? b.user.trim() : "";
  if (!USER.test(user)) return bad("enter your Discogs username");
  const note = typeof b.note === "string" ? b.note.replace(/[\u0000-\u001f<>]/g, " ").trim().slice(0, 140) : "";
  const jkey = "join:" + user.toLowerCase();
  const prev = await getJson(env, jkey);
  if (prev && prev.status === "declined") return bad("The owner of this Vinyl Watch declined this request.", 403);
  const day = "joincount:" + new Date().toISOString().slice(0, 10);
  const n = parseInt((await env.SUBS.get(day)) || "0", 10);
  if (n >= JOINS_PER_DAY) return bad("Too many requests today: try again tomorrow.", 429);
  const check = await discogsCheck(user);
  if (!check.ok) return bad(check.error);
  await env.SUBS.put(day, String(n + 1), { expirationTtl: 2 * 86400 });
  const claim = hex(16);
  const again = prev && prev.status === "pending" && prev.notified === false;   // owner not told yet
  await putJson(env, jkey, { user: check.user, note, at: new Date().toISOString(), status: "pending",
                             claim, notified: false }, 30);
  if (!again) await startWorkflow(env, { task: "joins" });   // tell the owner now
  return json({ ok: true, status: "pending", claim, user: check.user });
}

export async function onRequestGet({ request, env }) {
  if (!env.SUBS) return bad("joining isn't set up on this site yet", 503);
  const q = new URL(request.url).searchParams;
  const user = q.get("user") || "";
  if (!USER.test(user)) return bad("who?");

  // A member: who am I (and, for the owner, the requests waiting)
  if (q.get("key")) {
    const me = await member(env, user, q.get("key"));
    if (!me) return json({ ok: true, member: false });
    const out = { ok: true, member: true, admin: !!me.admin, user: me.user };
    if (me.admin) {
      const listed = await env.SUBS.list({ prefix: "join:" });
      const reqs = [];
      for (const k of listed.keys) {
        const r = await getJson(env, k.name);
        if (r && r.status === "pending") reqs.push({ user: r.user, note: r.note || "", at: r.at });
      }
      out.requests = reqs.sort((a, b) => String(a.at).localeCompare(String(b.at)));
    }
    return json(out);
  }

  // Someone who asked: how is it going?
  const claim = q.get("claim") || "";
  if (!HEX32.test(claim)) return bad("not a valid request");
  const req = await getJson(env, "join:" + user.toLowerCase());
  if (!req || req.claim !== claim) return json({ ok: true, status: "unknown" });
  if (req.status === "approved") return json({ ok: true, status: "approved", user: req.user, key: req.token });
  return json({ ok: true, status: req.status });
}
