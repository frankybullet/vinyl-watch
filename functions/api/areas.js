/*
 * Cloudflare Pages Function: /api/areas  ("Find record stores here" in the app)
 *   POST {user, key, lat, lon, radius_km, label?} -> queue an area search, start the workflow
 *   GET  ?id=...                            -> how that search is going
 *
 * Requests wait in the KV store bound as SUBS (key "area:<id>"); the workflow
 * handles them (areas.py). Only members may ask (username + private key, see
 * members.py), and everyone together gets DAILY_LIMIT searches a day.
 * To start the workflow straight away it needs GITHUB_TOKEN (a fine-grained
 * token that may only run this repository's workflows) and the GITHUB_REPO
 * variable; without them requests wait for the next daily run.
 */
const DAILY_LIMIT = 10;           // area searches per day, for everyone together
const MAX_RADIUS_KM = 25;
const USER = /^[A-Za-z0-9._-]{1,64}$/;
const ID = /^[a-f0-9]{16}$/;
const HEX32 = /^[a-f0-9]{32}$/;
// A member of this Vinyl Watch: their username and private key (see members.py).
async function isMember(env, user, key) {
  if (typeof user !== "string" || !USER.test(user) || typeof key !== "string" || !HEX32.test(key)) return false;
  const raw = await env.SUBS.get("member:" + user.toLowerCase());
  if (!raw) return false;
  try { return JSON.parse(raw).token === key; } catch { return false; }
}

const json = (data, status = 200) => new Response(JSON.stringify(data), {
  status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
const bad = (error, status = 400) => json({ ok: false, error }, status);

async function readBody(request) {
  if (Number(request.headers.get("Content-Length") || 0) > 2048) return null;
  try { return await request.json(); } catch { return null; }
}

export async function onRequestPost({ request, env }) {
  if (!env.SUBS) return bad("area search isn't set up on this site yet", 503);
  const b = await readBody(request);
  if (!b) return bad("expected JSON");
  if (typeof b.user !== "string" || !USER.test(b.user)) return bad("enter your Discogs username first (Options)");
  if (!(await isMember(env, b.user, b.key))) return bad("only members of this Vinyl Watch can look for new stores", 403);
  const lat = Number(b.lat), lon = Number(b.lon), radius = Number(b.radius_km);
  if (!Number.isFinite(lat) || Math.abs(lat) > 85 || !Number.isFinite(lon) || Math.abs(lon) > 180) {
    return bad("not a valid place");
  }
  if (!Number.isFinite(radius) || radius <= 0) return bad("not a valid distance");
  const radiusKm = Math.min(Math.max(radius, 0.3), MAX_RADIUS_KM);
  const label = typeof b.label === "string" ? b.label.replace(/[\u0000-\u001f<>]/g, "").trim().slice(0, 80) : "";

  const day = "areacount:" + new Date().toISOString().slice(0, 10);
  const n = parseInt((await env.SUBS.get(day)) || "0", 10);
  if (n >= DAILY_LIMIT) return bad(`no more than ${DAILY_LIMIT} area searches a day: try again tomorrow`, 429);
  await env.SUBS.put(day, String(n + 1), { expirationTtl: 2 * 86400 });

  const id = [...crypto.getRandomValues(new Uint8Array(8))].map((x) => x.toString(16).padStart(2, "0")).join("");
  const rec = { id, lat: +lat.toFixed(5), lon: +lon.toFixed(5), radius_km: +radiusKm.toFixed(2),
                user: b.user, label: label || null, status: "queued", created: new Date().toISOString() };
  await env.SUBS.put("area:" + id, JSON.stringify(rec), { expirationTtl: 60 * 86400 });

  let started = false;
  if (env.GITHUB_TOKEN && env.GITHUB_REPO) {
    const r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/crawl.yml/dispatches`, {
      method: "POST",
      headers: { Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "vinyl-watch-pages" },
      body: JSON.stringify({ ref: "main" }),
    }).catch(() => null);
    started = !!r && r.status === 204;
  }
  return json({ ok: true, id, started });
}

export async function onRequestGet({ request, env }) {
  if (!env.SUBS) return bad("area search isn't set up on this site yet", 503);
  const id = new URL(request.url).searchParams.get("id") || "";
  if (!ID.test(id)) return bad("not a valid request id");
  const raw = await env.SUBS.get("area:" + id);
  if (!raw) return bad("unknown request", 404);
  const rec = JSON.parse(raw);
  return json({ ok: true, status: rec.status, label: rec.label, result: rec.result || null,
                error: rec.error || null, created: rec.created });
}
