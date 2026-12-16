/*
 * Cloudflare Pages Function: /api/subscribe
 *   POST   {user, subscription}  -> remember this phone's push subscription for `user`
 *   DELETE {endpoint}            -> forget it
 * Subscriptions live in the KV store bound as SUBS (see push.py, which binds it
 * in wrangler.toml at deploy time and reads it in the daily run).
 */
const USER = /^[A-Za-z0-9._-]{1,64}$/;
// Only real browser push services may be stored as endpoints.
const PUSH_HOSTS = [/(^|\.)push\.apple\.com$/, /^fcm\.googleapis\.com$/, /(^|\.)notify\.windows\.com$/,
                    /(^|\.)push\.services\.mozilla\.com$/];
const B64URL = /^[A-Za-z0-9_-]+={0,2}$/;

const json = (data, status = 200) => new Response(JSON.stringify(data), {
  status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
const bad = (error, status = 400) => json({ ok: false, error }, status);

async function keyFor(endpoint) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(endpoint));
  return "sub:" + [...new Uint8Array(digest)].slice(0, 16).map((b) => b.toString(16).padStart(2, "0")).join("");
}

function validEndpoint(endpoint) {
  if (typeof endpoint !== "string" || endpoint.length > 1000) return false;
  let u;
  try { u = new URL(endpoint); } catch { return false; }
  return u.protocol === "https:" && PUSH_HOSTS.some((re) => re.test(u.hostname));
}

async function readBody(request) {
  if (Number(request.headers.get("Content-Length") || 0) > 4096) return null;
  try { return await request.json(); } catch { return null; }
}

export async function onRequestPost({ request, env }) {
  if (!env.SUBS) return bad("notifications aren't set up on this site yet", 503);
  const body = await readBody(request);
  if (!body) return bad("expected JSON");
  const { user, subscription } = body;
  if (typeof user !== "string" || !USER.test(user)) return bad("not a valid Discogs username");
  const keys = subscription && subscription.keys;
  if (!subscription || !validEndpoint(subscription.endpoint) || !keys ||
      typeof keys.p256dh !== "string" || !B64URL.test(keys.p256dh) || keys.p256dh.length > 200 ||
      typeof keys.auth !== "string" || !B64URL.test(keys.auth) || keys.auth.length > 100) {
    return bad("not a valid push subscription");
  }
  // Only usernames this site publishes.
  const site = await env.ASSETS.fetch(new URL("/data/site.json", request.url)).then((r) => r.json()).catch(() => null);
  const users = (site && site.users || []).map((u) => String(u).toLowerCase());
  if (!users.includes(user.toLowerCase())) return bad("this username isn't on this Vinyl Watch", 404);
  await env.SUBS.put(await keyFor(subscription.endpoint), JSON.stringify({
    user, created: new Date().toISOString(),
    subscription: { endpoint: subscription.endpoint, keys: { p256dh: keys.p256dh, auth: keys.auth } },
  }));
  return json({ ok: true });
}

export async function onRequestDelete({ request, env }) {
  if (!env.SUBS) return bad("notifications aren't set up on this site yet", 503);
  const body = await readBody(request);
  if (!body || !validEndpoint(body.endpoint)) return bad("not a valid push subscription");
  await env.SUBS.delete(await keyFor(body.endpoint));
  return json({ ok: true });
}
