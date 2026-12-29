"""Analyze any searched company inside the Firebase page (live.html), with no Streamlit server.

The page runs this file and the dashboard's own Python (app.py, buffett.py, graham.py, live.py ...)
in the browser with Pyodide, so a searched company gets exactly the same tests, valuation and page as
a watchlist company. Browsers cannot call the SEC or the price services directly (no CORS, and the SEC
asks every request to name a contact), so every request goes through the dashboard's Cloudflare
Worker (worker/worker.js), which adds the SEC contact and the price-service key as Worker secrets.

    setup(worker_url)        point the data sources at the Worker
    render(ticker) -> str    the complete HTML page for one company, built like build_site.py's pages
"""

from __future__ import annotations

import os

import pandas as pd

import collect_prices
import config
import sec

WORKER = ""


def _quote_via_worker(symbol: str) -> dict | None:
    """Latest trade through the Worker (Public.com when its key is set there, else Yahoo)."""
    import requests
    try:
        r = requests.get(f"{WORKER}/quote/{symbol.replace('-', '.')}", timeout=20)
        if r.status_code != 200:
            return None
        q = r.json()
        price, stamp = q.get("price"), q.get("time")
        if not price or not stamp:
            return None
        ts = pd.Timestamp(stamp)
        ts = ts.tz_convert("America/New_York") if ts.tzinfo else ts
        return {"price": float(price), "date": ts.strftime("%Y-%m-%d"), "time": ts.strftime("%-I:%M %p ET"),
                "status": q.get("source", "live")}
    except Exception:
        return None


def _history_via_worker(ticker: str, start: str) -> tuple[pd.DataFrame, str]:
    """Daily closes through the Worker: Public.com if the Worker has its key, then Nasdaq, Stooq, Yahoo."""
    import requests
    r = requests.get(f"{WORKER}/history/{ticker.replace('-', '.')}", params={"start": start}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(r.text[:200] or f"HTTP {r.status_code}")
    j = r.json()
    rows = j.get("bars") or []
    if not rows:
        raise RuntimeError(f"no prices for {ticker}")
    out = pd.DataFrame({"ticker": ticker, "date": pd.to_datetime([b[0] for b in rows]),
                        "close": pd.to_numeric([b[1] for b in rows], errors="coerce")}).dropna()
    return out.drop_duplicates("date", keep="last").sort_values("date"), j.get("source", "worker")


def say(step: str) -> None:
    """Tell the page which step the analysis is on (shown in its progress window)."""
    try:
        import js
        js.postMessage(js.JSON.parse('{"step": "%s"}' % step))
    except Exception:
        pass


def _announce(module, name: str, step: str, when=None) -> None:
    """Wrap module.name so each call first reports `step` (once per call, unless `when` says no)."""
    f = getattr(module, name)
    if getattr(f, "_announces", False):
        return

    def wrapped(*a, **k):
        if when is None or when(*a, **k):
            say(step)
        return f(*a, **k)
    wrapped._announces = True
    setattr(module, name, wrapped)


def _progress_hooks() -> None:
    import berkshire
    import buffett
    import damodaran
    import graham
    import live
    _announce(live, "_get_json", "sec", when=lambda url, *a, **k: "/sec/tickers" not in str(url))
    _announce(collect_prices, "daily_prices", "prices")
    _announce(collect_prices, "fetch_quote", "quote")
    _announce(buffett, "assess", "buffett")
    _announce(berkshire, "position", "berkshire")
    _announce(graham, "assess", "graham")
    _announce(damodaran, "story", "damodaran")
    _announce(damodaran, "verdict", "page")


def setup(worker_url: str) -> None:
    global WORKER
    WORKER = worker_url.rstrip("/")
    try:                                       # requests -> the browser's own HTTP (synchronous, in a Web Worker)
        import pyodide_http
        pyodide_http.patch_all()
    except ImportError:
        pass
    config.SEC_USER_AGENT = "set by the Worker"
    sec.headers = lambda: {}                   # browsers do not let pages set the User-Agent; the Worker does
    config.SEC_TICKERS_URL = f"{WORKER}/sec/tickers"
    config.SEC_FACTS_URL = WORKER + "/sec/facts/CIK{cik:010d}.json"
    config.SEC_SUBMISSIONS_URL = WORKER + "/sec/submissions/CIK{cik:010d}.json"
    collect_prices.daily_prices = _history_via_worker
    collect_prices.fetch_quote_public = _quote_via_worker
    collect_prices.fetch_quote = _quote_via_worker
    collect_prices.fetch_market_cap = lambda symbol: None
    os.environ["BUILDING_STATIC_SITE"] = "1"
    _progress_hooks()


def render(ticker: str) -> str:
    """The whole page for `ticker`, the same layout as the pre-built watchlist pages."""
    import build_site
    import live
    live.collect_prices = collect_prices            # live.py looks prices up through this module
    t = ticker.strip().upper()
    build_site.PICK["ticker"] = t
    body = build_site._run_app()
    tickers = list(config.WATCHLIST)
    names = {k: f"{k} · {v if isinstance(v, str) else v.get('name', k)}" for k, v in config.WATCHLIST.items()}
    if t not in names:
        lst = pd.read_csv(config.SEC_TICKERS_FILE) if config.SEC_TICKERS_FILE.exists() else pd.DataFrame()
        hit = lst[lst["ticker"].astype(str).str.upper() == t] if len(lst) else lst
        nm = str(hit["name"].iloc[0]) if len(hit) else t
        names[t] = f"{t} · {nm.title() if nm.isupper() else nm}"
    return build_site._doc(body, t, tickers, names, "")
