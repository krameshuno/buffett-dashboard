// Buffett dashboard live search (Cloudflare Worker, free plan).
// The Firebase page analyzes any searched company in the browser with the dashboard's own Python
// (Pyodide, see web_live.py). Browsers cannot call the SEC or price services directly, so the page
// asks this Worker, which adds the SEC contact (a Worker secret), reads prices, and caches answers.
//   GET /sec/tickers                       every ticker the SEC lists
//   GET /sec/facts/CIK##########.json      a company's XBRL figures (10-K and 10-Q)
//   GET /sec/submissions/CIK##########.json its filings list and industry code
//   GET /history/SYMBOL?start=YYYY-MM-DD   daily closes {source, bars: [[date, close], ...]}
//   GET /quote/SYMBOL                      latest trade {price, time, source}
// Only these read-only paths are served; nothing else is passed on.
// Deployed by .github/workflows/chat_worker.yml in krameshuno/bsu-enrollment-dashboard (it holds the
// Cloudflare token); start that workflow by hand after changing this file.

const ALLOWED = [
  "https://buffett-value-check.web.app",
  "https://buffett-value-check.firebaseapp.com",
  "https://krameshuno.github.io",
  "http://localhost:8765",
  "http://127.0.0.1:8767",
];
const DEV_PREVIEW_RE = /^https:\/\/buffett-value-check--dev-[a-z0-9-]+\.web\.app$/;
const isAllowedOrigin = o => ALLOWED.includes(o) || DEV_PREVIEW_RE.test(o || "");
const BROWSER = {
  "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
  "Accept": "application/json, text/plain, */*",
  "Accept-Language": "en-US,en;q=0.9",
};
const DEFAULT_UA = "Buffett Stock Dashboard live search (buffett-value-check.web.app)";
const PUBLIC_API = "https://api.public.com";

function cors(origin) {
  return {
    "Access-Control-Allow-Origin": isAllowedOrigin(origin) ? origin : ALLOWED[0],
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
    "Vary": "Origin",
  };
}

const json = (obj, status, origin, maxAge = 0) => new Response(JSON.stringify(obj), {
  status, headers: { "Content-Type": "application/json", "Cache-Control": `public, max-age=${maxAge}`, ...cors(origin) },
});

// Cloudflare's cache in front of every upstream answer (shared by everyone who searches).
async function cached(request, ctx, key, seconds, make) {
  const cache = caches.default, k = new Request(`https://buffett-live.cache/${key}`);
  const hit = await cache.match(k);
  if (hit) return hit;
  const res = await make();
  if (res.ok) {
    const copy = new Response(res.body, res);
    copy.headers.set("Cache-Control", `public, max-age=${seconds}`);
    ctx.waitUntil(cache.put(k, copy.clone()));
    return copy;
  }
  return res;
}

async function sec(env, url) {
  const r = await fetch(url, { headers: { "User-Agent": (env.SEC_USER_AGENT || DEFAULT_UA).trim(),
                                          "Accept-Encoding": "gzip, deflate" } });
  return new Response(r.body, { status: r.status, headers: { "Content-Type": "application/json" } });
}

// ---- Public.com (only with the PUBLIC_API_SECRET secret) ----
let token = null, tokenAt = 0, account = null;
async function publicToken(env) {
  if (!env.PUBLIC_API_SECRET) return null;
  if (token && Date.now() - tokenAt < 50 * 60e3) return token;
  const r = await fetch(`${PUBLIC_API}/userapiauthservice/personal/access-tokens`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ validityInMinutes: 60, secret: env.PUBLIC_API_SECRET.trim() }),
  });
  if (!r.ok) throw new Error(`Public.com sign-in ${r.status}`);
  token = (await r.json()).accessToken; tokenAt = Date.now();
  return token;
}

async function historyPublic(env, sym) {
  const t = await publicToken(env);
  if (!t) throw new Error("no Public.com key");
  const r = await fetch(`${PUBLIC_API}/userapigateway/historicdata/EQUITY/${encodeURIComponent(sym)}/TEN_YEARS`,
                        { headers: { Authorization: `Bearer ${t}` } });
  if (!r.ok) throw new Error(`Public.com ${r.status}`);
  const j = await r.json();
  const bars = (j.regularMarket?.bars || []).map(b => [String(b.timestamp).slice(0, 10), +b.close]);
  const last = j.lastRegularTradingSessionClose;
  if (last?.close && last?.closeDate) bars.push([String(last.closeDate).slice(0, 10), +last.close]);
  if (!bars.length) throw new Error("Public.com: no bars");
  return bars;
}

async function historyNasdaq(sym, start) {
  const u = `https://api.nasdaq.com/api/quote/${encodeURIComponent(sym)}/historical?assetclass=stocks&fromdate=${start}&limit=9999`;
  const r = await fetch(u, { headers: BROWSER });
  if (!r.ok) throw new Error(`Nasdaq ${r.status}`);
  const rows = (await r.json())?.data?.tradesTable?.rows || [];
  const bars = rows.map(x => {
    const [m, d, y] = String(x.date).split("/");
    return [`${y}-${m}-${d}`, parseFloat(String(x.close).replace(/[$,]/g, ""))];
  }).filter(b => b[1] > 0).reverse();
  if (!bars.length) throw new Error("Nasdaq: no rows");
  return bars;
}

async function yahooChart(sym, range) {
  const u = `https://query2.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym.replace(".", "-"))}?range=${range}&interval=1d`;
  const r = await fetch(u, { headers: BROWSER });
  if (!r.ok) throw new Error(`Yahoo ${r.status}`);
  const res = (await r.json())?.chart?.result?.[0];
  if (!res) throw new Error("Yahoo: no result");
  return res;
}

async function historyYahoo(sym) {
  const res = await yahooChart(sym, "11y");
  const ts = res.timestamp || [], close = res.indicators?.quote?.[0]?.close || [];
  const bars = [];
  for (let i = 0; i < ts.length; i++) if (close[i] > 0) bars.push([new Date(ts[i] * 1000).toISOString().slice(0, 10), close[i]]);
  if (!bars.length) throw new Error("Yahoo: no prices");
  return bars;
}

// Today's bar during trading hours is a session in progress, not a close: leave it to the live quote.
function sessionOpen() {
  const ny = new Date(new Date().toLocaleString("en-US", { timeZone: "America/New_York" }));
  return { today: `${ny.getFullYear()}-${String(ny.getMonth() + 1).padStart(2, "0")}-${String(ny.getDate()).padStart(2, "0")}`,
           open: ny.getDay() > 0 && ny.getDay() < 6 && ny.getHours() < 16 };
}

async function history(env, sym, start) {
  const errors = [], { today, open } = sessionOpen();
  // Daily closes first (Nasdaq, then Yahoo): the tests need the price at each fiscal year-end, and
  // Public.com's ten-year view has only monthly bars.
  for (const [name, f] of [["nasdaq", () => historyNasdaq(sym, start)], ["yahoo", () => historyYahoo(sym)],
                           ["public", () => historyPublic(env, sym)]]) {
    if (name === "public" && !env.PUBLIC_API_SECRET) continue;
    try {
      const bars = (await f()).filter(b => b[0] >= start && !(open && b[0] === today));
      if (bars.length) return { source: name, bars };
      errors.push(`${name}: no prices since ${start}`);
    } catch (e) { errors.push(String(e.message || e)); }
  }
  throw new Error(errors.join("; "));
}

async function quote(env, sym) {
  if (env.PUBLIC_API_SECRET) {
    try {
      const t = await publicToken(env), h = { Authorization: `Bearer ${t}`, "Content-Type": "application/json" };
      if (!account) account = (await (await fetch(`${PUBLIC_API}/userapigateway/trading/account`, { headers: h })).json())
        ?.accounts?.[0]?.accountId;
      const r = await fetch(`${PUBLIC_API}/userapigateway/marketdata/${encodeURIComponent(account)}/quotes`, {
        method: "POST", headers: h, body: JSON.stringify({ instruments: [{ symbol: sym, type: "EQUITY" }] }) });
      const q = (await r.json())?.quotes?.[0];
      if (q?.last && (q.lastTimestamp || q.timestamp)) return { price: +q.last, time: q.lastTimestamp || q.timestamp, source: "public" };
    } catch (e) { /* fall back to Yahoo */ }
  }
  const meta = (await yahooChart(sym, "1d")).meta || {};
  if (!meta.regularMarketPrice || !meta.regularMarketTime) throw new Error("no quote");
  return { price: meta.regularMarketPrice, time: new Date(meta.regularMarketTime * 1000).toISOString(), source: "yahoo" };
}

export default {
  async fetch(request, env, ctx) {
    const origin = request.headers.get("Origin") || "";
    if (request.method === "OPTIONS") return new Response(null, { headers: cors(origin) });
    if (request.method !== "GET") return json({ error: "GET only" }, 405, origin);
    if (env.LIMIT) {
      const { success } = await env.LIMIT.limit({ key: request.headers.get("CF-Connecting-IP") || "x" });
      if (!success) return json({ error: "Too many requests; try again in a minute." }, 429, origin);
    }
    const url = new URL(request.url), p = url.pathname;
    const withCors = res => { const out = new Response(res.body, res); for (const [k, v] of Object.entries(cors(origin))) out.headers.set(k, v); return out; };
    try {
      if (p === "/sec/tickers")
        return withCors(await cached(request, ctx, "tickers", 86400, () => sec(env, "https://www.sec.gov/files/company_tickers.json")));
      let m = p.match(/^\/sec\/(facts|submissions)\/(CIK\d{10})\.json$/);
      if (m) {
        const up = m[1] === "facts" ? `https://data.sec.gov/api/xbrl/companyfacts/${m[2]}.json`
                                    : `https://data.sec.gov/submissions/${m[2]}.json`;
        return withCors(await cached(request, ctx, `${m[1]}/${m[2]}`, 6 * 3600, () => sec(env, up)));
      }
      m = p.match(/^\/history\/([A-Za-z0-9.\-]{1,12})$/);
      if (m) {
        const start = /^\d{4}-\d{2}-\d{2}$/.test(url.searchParams.get("start") || "") ? url.searchParams.get("start") : "2015-01-01";
        const sym = m[1].toUpperCase();
        return withCors(await cached(request, ctx, `h3/${sym}/${start}`, 900,
          async () => json(await history(env, sym, start), 200, origin, 3600)));
      }
      m = p.match(/^\/quote\/([A-Za-z0-9.\-]{1,12})$/);
      if (m) {
        const sym = m[1].toUpperCase();
        return withCors(await cached(request, ctx, `quote/${sym}`, 60, async () => json(await quote(env, sym), 200, origin, 60)));
      }
      if (p === "/" || p === "/health") return json({ ok: true, sec_contact_set: !!env.SEC_USER_AGENT,
                                                       public_key_set: !!env.PUBLIC_API_SECRET }, 200, origin);
      return json({ error: "Unknown path" }, 404, origin);
    } catch (e) {
      return json({ error: String(e.message || e) }, 502, origin);
    }
  },
};
