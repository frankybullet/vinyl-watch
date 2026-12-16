/*
 * Cloudflare Pages Function: /api/areas  ("Find record stores here" in the app)
 *   POST {code, lat, lon, radius_km, user?, label?} -> queue an area search, start the workflow
 *   GET  ?id=...                                   -> how that search is going
 *
 * Requests wait in the KV store bound as SUBS (key "area:<id>"); the daily
 * workflow handles them (areas.py). Needs the AREA_CODE secret (the access code
 * people type in the app) and, to start the workflow straight away, GITHUB_TOKEN
 * (a fine-grained token that may only run this repository's workflows) and the
 * GITHUB_REPO variable. Without GITHUB_TOKEN requests wait for the next daily run.
 */
const DAILY_LIMIT = 6;            // area searches per day, for everyone together
const MAX_RADIUS_KM = 25;
const USER = /^[A-Za-z0-9._-]{1,64}$/;
const ID = /^[a-f0-9]{16}$/;

const json = (data, status = 200) => new Response(JSON.stringify(data), {
  status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
const bad = (error, status = 400) => json({ ok: false, error }, status);

async function sameSecret(a, b) {
  // Compare digests so the time taken doesn't depend on how much of the code is right.
  const enc = new TextEncoder();
  const [x, y] = await Promise.all([a, b].map((s) => crypto.subtle.digest("SHA-256", enc.encode(String(s)))));
  const u = new Uint8Array(x), v = new Uint8Array(y);
  let diff = 0;
  for (let i = 0; i < u.length; i++) diff |= u[i] ^ v[i];
  return diff === 0;
}

async function readBody(request) {
  if (Number(request.headers.get("Content-Length") || 0) > 2048) return null;
  try { return await request.json(); } catch { return null; }
}

export async function onRequestPost({ request, env }) {
  if (!env.SUBS || !env.AREA_CODE) return bad("area search isn't set up on this site yet", 503);
  const b = await readBody(request);
  if (!b) return bad("expected JSON");
  if (typeof b.code !== "string" || !(await sameSecret(b.code.trim(), env.AREA_CODE))) {
    return bad("wrong access code", 403);
  }
  const lat = Number(b.lat), lon = Number(b.lon), radius = Number(b.radius_km);
  if (!Number.isFinite(lat) || Math.abs(lat) > 85 || !Number.isFinite(lon) || Math.abs(lon) > 180) {
    return bad("not a valid place");
  }
  if (!Number.isFinite(radius) || radius < 0.3 || radius > MAX_RADIUS_KM) {
    return bad(`the area must be between 0.3 and ${MAX_RADIUS_KM} km across: zoom in a little`);
  }
  if (b.user != null && b.user !== "" && (typeof b.user !== "string" || !USER.test(b.user))) {
    return bad("not a valid Discogs username");
  }
  const label = typeof b.label === "string" ? b.label.replace(/[\u0000-\u001f<>]/g, "").trim().slice(0, 80) : "";

  const day = "areacount:" + new Date().toISOString().slice(0, 10);
  const n = parseInt((await env.SUBS.get(day)) || "0", 10);
  if (n >= DAILY_LIMIT) return bad(`no more than ${DAILY_LIMIT} area searches a day: try again tomorrow`, 429);
  await env.SUBS.put(day, String(n + 1), { expirationTtl: 2 * 86400 });

  const id = [...crypto.getRandomValues(new Uint8Array(8))].map((x) => x.toString(16).padStart(2, "0")).join("");
  const rec = { id, lat: +lat.toFixed(5), lon: +lon.toFixed(5), radius_km: +radius.toFixed(2),
                user: b.user || null, label: label || null, status: "queued", created: new Date().toISOString() };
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
