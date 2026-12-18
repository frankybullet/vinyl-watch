/*
 * Cloudflare Pages Function: /api/looks  (where the app is being used)
 *   POST {user, key, lat, lon, radius_km} -> "I'm looking here"
 *
 * The daily run reads only the shops in places someone looked at in the last
 * LOOK_DAYS days (publish.py), so a city you've left stops being read. Looks
 * are kept in the KV store bound as SUBS, one key per user and ~10 km cell
 * ("look:<user>:<lat>,<lon>"), with the circle in the key's metadata, and
 * expire by themselves.
 *
 * Looking at a place that isn't being read yet (no look of yours covers it)
 * starts the workflow straight away, so its shops are fresh within the hour:
 * at most RUNS_PER_DAY times a day. The run still reads each shop at most
 * once a day (crawl_every_hours). Only members count (username + private key).
 */
const LOOK_DAYS = 3;
const RUNS_PER_DAY = 6;
const MAX_RADIUS_KM = 50;
const USER = /^[A-Za-z0-9._-]{1,64}$/;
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

function distanceKm(lat1, lon1, lat2, lon2) {
  const r = Math.PI / 180, a = Math.sin((lat2 - lat1) * r / 2) ** 2 +
    Math.cos(lat1 * r) * Math.cos(lat2 * r) * Math.sin((lon2 - lon1) * r / 2) ** 2;
  return 12742 * Math.asin(Math.sqrt(a));
}

export async function onRequestPost({ request, env }) {
  if (!env.SUBS) return bad("not set up on this site yet", 503);
  if (Number(request.headers.get("Content-Length") || 0) > 1024) return bad("too big");
  let b;
  try { b = await request.json(); } catch { return bad("expected JSON"); }
  if (!b || typeof b.user !== "string" || !USER.test(b.user)) return bad("no username");
  const user = b.user.toLowerCase();
  if (!(await isMember(env, b.user, b.key))) return bad("not a member of this Vinyl Watch", 403);
  const lat = Number(b.lat), lon = Number(b.lon), radius = Number(b.radius_km);
  if (!Number.isFinite(lat) || Math.abs(lat) > 85 || !Number.isFinite(lon) || Math.abs(lon) > 180) return bad("not a valid place");
  if (!Number.isFinite(radius) || radius <= 0) return bad("not a valid distance");
  const km = +Math.min(Math.max(radius, 0.5), MAX_RADIUS_KM).toFixed(1);

  // Already being read? Yes if one of this user's current looks covers this spot.
  const prefix = `look:${user}:`;
  const listed = await env.SUBS.list({ prefix });
  const covered = listed.keys.some((k) => k.metadata &&
    distanceKm(lat, lon, k.metadata.lat, k.metadata.lon) <= Math.max(k.metadata.radius_km, 5));

  const meta = { lat: +lat.toFixed(4), lon: +lon.toFixed(4), radius_km: km, at: new Date().toISOString() };
  const key = `${prefix}${lat.toFixed(1)},${lon.toFixed(1)}`;
  await env.SUBS.put(key, JSON.stringify(meta), { expirationTtl: LOOK_DAYS * 86400, metadata: meta });

  let started = false;
  if (!covered && env.GITHUB_TOKEN && env.GITHUB_REPO) {
    const day = "lookruns:" + new Date().toISOString().slice(0, 10);
    const n = parseInt((await env.SUBS.get(day)) || "0", 10);
    if (n < RUNS_PER_DAY) {
      await env.SUBS.put(day, String(n + 1), { expirationTtl: 2 * 86400 });
      const r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/crawl.yml/dispatches`, {
        method: "POST",
        headers: { Authorization: `Bearer ${env.GITHUB_TOKEN}`, Accept: "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "vinyl-watch-pages" },
        body: JSON.stringify({ ref: "main" }),
      }).catch(() => null);
      started = !!r && r.status === 204;
    }
  }
  return json({ ok: true, new_place: !covered, started });
}
