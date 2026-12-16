/*
 * Vinyl Watch search, in the browser. Mirrors search.py (same filters, same
 * order: distance, then match quality, then price) so the published static map
 * gives the same answers as the local app. tests/test_static.py checks they agree.
 * Works in a page (window.VWSearch) and in Node (require), for the tests.
 */
(function (root) {
  "use strict";
  const EARTH_KM = 6371.0088;
  const KIND_RANK = { exact: 0, other_pressing: 1, title: 2 };

  function distanceKm(lat1, lon1, lat2, lon2) {
    const r = Math.PI / 180;
    const p1 = lat1 * r, p2 = lat2 * r, dp = (lat2 - lat1) * r, dl = (lon2 - lon1) * r;
    const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    return 2 * EARTH_KM * Math.asin(Math.sqrt(Math.min(1, a)));
  }

  const round2 = (x) => Math.round(x * 100) / 100;
  const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);   // code-point order, like Python

  /**
   * stores:  [{slug, name, type, address, lat, lon, url, last_read}]
   * matches: [{store: slug, kind, first_seen, record: {...}, listing: {..., price_cents}}]
   * opts:    {lat, lon, radiusKm, bbox: [south, west, north, east], kinds: [..], types: [..], maxPrice}
   */
  function search(stores, matches, opts = {}) {
    let { lat = null, lon = null } = opts;
    const { radiusKm = null, bbox = null, maxPrice = null } = opts;
    const kinds = opts.kinds && opts.kinds.length ? new Set(opts.kinds) : null;
    const types = opts.types && opts.types.length ? new Set(opts.types) : null;
    if (radiusKm != null && (lat == null || lon == null)) throw new Error("a radius needs a centre point (lat and lon)");
    if (bbox && (lat == null || lon == null)) { lat = (bbox[0] + bbox[2]) / 2; lon = (bbox[1] + bbox[3]) / 2; }

    const area = [];
    for (const s of stores) {
      if (s.lat == null || s.lon == null || s.type === "none") continue;   // pin only, no stock
      if (types && !types.has(s.type)) continue;
      if (bbox && !(bbox[0] <= s.lat && s.lat <= bbox[2] && bbox[1] <= s.lon && s.lon <= bbox[3])) continue;
      const d = lat != null && lon != null ? distanceKm(lat, lon, s.lat, s.lon) : null;
      if (radiusKm != null && d != null && d > radiusKm) continue;
      area.push({ slug: s.slug, name: s.name, type: s.type, address: s.address, lat: s.lat, lon: s.lon,
                  url: s.url, distance_km: d == null ? null : round2(d), last_read: s.last_read, matches: 0 });
    }
    const bySlug = new Map(area.map((s) => [s.slug, s]));

    const results = [];
    for (const m of matches) {
      const s = bySlug.get(m.store);
      if (!s) continue;
      if (kinds && !kinds.has(m.kind)) continue;
      const pc = m.listing.price_cents;
      if (maxPrice != null && pc != null && pc > maxPrice * 100) continue;
      s.matches += 1;
      results.push({ ...m, store: { slug: s.slug, name: s.name, address: s.address, lat: s.lat, lon: s.lon,
                                    distance_km: s.distance_km, last_read: s.last_read } });
    }
    const dist = (x) => (x.store.distance_km == null ? 0 : x.store.distance_km);
    results.sort((a, b) =>
      dist(a) - dist(b) ||
      KIND_RANK[a.kind] - KIND_RANK[b.kind] ||
      (a.listing.price_cents == null) - (b.listing.price_cents == null) ||
      (a.listing.price_cents || 0) - (b.listing.price_cents || 0) ||
      cmp(a.record.artist, b.record.artist) || cmp(a.record.title, b.record.title));
    area.sort((a, b) => (a.distance_km || 0) - (b.distance_km || 0) || cmp(a.name, b.name));
    return { center: lat != null && lon != null ? { lat, lon } : null, radius_km: radiusKm,
             stores: area, results, total: results.length };
  }

  const api = { distanceKm, search, KIND_RANK };
  root.VWSearch = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
