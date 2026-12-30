// DeckDeck anonymous usage statistics — Cloudflare Worker + D1.
//
// POST /hit   {install_id, version, language, os, event}  (or GET /hit?...)
// GET  /summary  aggregated counters for the public dashboard and the app.
//
// Privacy: install_id is hashed with HMAC-SHA256(STATS_SALT, install_id) before
// storage; raw install_id, IP addresses and any personal data are never stored.

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...CORS },
  });
}

const clean = (v, max = 64) => String(v ?? "").replace(/[^\w.\-+ ]/g, "").slice(0, max);

async function hmacHex(secret, text) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    enc.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(text));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
    if (url.pathname === "/hit" && (request.method === "POST" || request.method === "GET")) {
      return handleHit(request, env, url);
    }
    if (url.pathname === "/summary" && request.method === "GET") return handleSummary(env);
    if (url.pathname === "/" && request.method === "GET") {
      return json({ ok: true, service: "deckdeck-stats", endpoints: ["/hit", "/summary"] });
    }
    return json({ ok: false, error: "not_found" }, 404);
  },
};

async function handleHit(request, env, url) {
  let body;
  try {
    if (request.method === "GET") {
      const p = url.searchParams;
      body = {
        install_id: p.get("install_id"),
        version: p.get("version"),
        language: p.get("language"),
        os: p.get("os"),
        event: p.get("event"),
      };
    } else {
      const text = await request.text();
      if (text.length > 2048) return json({ ok: false, error: "too_large" }, 413);
      body = JSON.parse(text);
    }
  } catch {
    return json({ ok: false, error: "bad_json" }, 400);
  }
  if (!body || typeof body !== "object") return json({ ok: false, error: "bad_json" }, 400);
  const installId = clean(body.install_id, 64);
  if (!/^[0-9a-fA-F-]{16,64}$/.test(installId)) return json({ ok: false, error: "bad_install_id" }, 400);

  const day = new Date().toISOString().slice(0, 10);
  const uid = await hmacHex(env.STATS_SALT, installId);
  await env.DB.prepare(
    "INSERT INTO hits (day, uid, version, language, os, event, country) VALUES (?, ?, ?, ?, ?, ?, ?) " +
      "ON CONFLICT(day, uid) DO UPDATE SET version = excluded.version, language = excluded.language, " +
      "os = excluded.os, event = excluded.event, country = excluded.country"
  )
    .bind(
      day,
      uid,
      clean(body.version, 24) || "unknown",
      clean(body.language, 8) || "unknown",
      clean(body.os, 48) || "unknown",
      clean(body.event, 16) || "start",
      clean(request.cf?.country || "", 2)
    )
    .run();
  return json({ ok: true });
}

async function handleSummary(env) {
  const today = new Date().toISOString().slice(0, 10);
  const monthAgo = new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10);
  const total = await env.DB.prepare("SELECT COUNT(DISTINCT uid) AS n FROM hits").first("n");
  const dau = await env.DB.prepare("SELECT COUNT(DISTINCT uid) AS n FROM hits WHERE day = ?").bind(today).first("n");
  const mau = await env.DB.prepare("SELECT COUNT(DISTINCT uid) AS n FROM hits WHERE day >= ?").bind(monthAgo).first("n");
  const versions = await env.DB.prepare(
    "SELECT version, COUNT(DISTINCT uid) AS users FROM hits GROUP BY version ORDER BY users DESC LIMIT 12"
  ).all();
  const osStats = await env.DB.prepare(
    "SELECT os, COUNT(DISTINCT uid) AS users FROM hits GROUP BY os ORDER BY users DESC LIMIT 12"
  ).all();
  const languages = await env.DB.prepare(
    "SELECT language, COUNT(DISTINCT uid) AS users FROM hits GROUP BY language ORDER BY users DESC"
  ).all();
  const countries = await env.DB.prepare(
    "SELECT country, COUNT(DISTINCT uid) AS users FROM hits WHERE country != '' GROUP BY country ORDER BY users DESC LIMIT 20"
  ).all();
  const daily = await env.DB.prepare(
    "SELECT day, COUNT(DISTINCT uid) AS users FROM hits WHERE day >= ? GROUP BY day ORDER BY day"
  )
    .bind(monthAgo)
    .all();
  return json({
    total_users: total || 0,
    dau: dau || 0,
    mau: mau || 0,
    versions: versions.results || [],
    os: osStats.results || [],
    languages: languages.results || [],
    countries: countries.results || [],
    daily: daily.results || [],
    generated_at: new Date().toISOString(),
  });
}
