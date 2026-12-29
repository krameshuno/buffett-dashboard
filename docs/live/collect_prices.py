"""Collect stock prices for the watchlist from Nasdaq's free feeds (Stooq, then Yahoo, as backups).

Writes data/raw/prices_weekly.csv (the last close of each week, 10 years, split-adjusted)
and data/raw/prices_latest.csv (the latest price). During trading hours the latest price is
the last trade from Nasdaq's quote feed (delayed about 15 minutes); once a day's official
close is published, the close is used. If a ticker fails, its previous prices stay on file.

Run:  python collect_prices.py
"""

from __future__ import annotations

import re
import sys
import os
import time
from datetime import datetime, timezone

import requests

import pandas as pd

import config
from pipeline_utils import read_csv_or_none, request_with_retry, update_metadata, write_csv_if_changed


YAHOO_CHART_URL = "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
NASDAQ_DOWN_AFTER = 2        # consecutive Nasdaq failures before the run switches to Yahoo
_nasdaq_failures = 0


def fetch_history(symbol: str, start: str) -> dict:
    url = config.NASDAQ_HISTORY_URL.format(symbol=symbol)
    params = {"assetclass": "stocks", "fromdate": start, "limit": 9999}
    return request_with_retry("GET", url, attempts=2, params=params, headers=config.BROWSER_HEADERS).json()


def fetch_history_yahoo(ticker: str) -> pd.DataFrame:
    """Daily closes from Yahoo Finance's chart feed (split-adjusted), the backup source."""
    time.sleep(1.5)                            # Yahoo limits quick bursts of requests
    r = requests.get(YAHOO_CHART_URL.format(symbol=ticker), params={
        "range": f"{config.PRICE_YEARS + 1}y", "interval": "1d", "events": "split"},
        headers=config.BROWSER_HEADERS, timeout=30)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    out = pd.DataFrame({"ticker": ticker,
                        "date": pd.to_datetime(res["timestamp"], unit="s").normalize(),
                        "close": pd.to_numeric(closes, errors="coerce")}).dropna()
    if out.empty:
        raise RuntimeError(f"Yahoo returned no prices for {ticker}")
    return out.drop_duplicates("date", keep="last").sort_values("date")


STOOQ_URL = "https://stooq.com/q/d/l/"


def fetch_history_stooq(ticker: str, start: str) -> pd.DataFrame:
    """Daily closes from Stooq's free CSV download (split-adjusted), a backup source."""
    r = requests.get(STOOQ_URL, params={"s": f"{ticker.lower()}.us", "i": "d", "d1": start.replace("-", "")},
                     headers=config.BROWSER_HEADERS, timeout=30)
    r.raise_for_status()
    from io import StringIO
    df = pd.read_csv(StringIO(r.text))
    if "Close" not in df or df.empty:
        raise RuntimeError(f"Stooq returned no prices for {ticker}: {r.text[:80]}")
    return pd.DataFrame({"ticker": ticker, "date": pd.to_datetime(df["Date"]),
                         "close": pd.to_numeric(df["Close"], errors="coerce")}).dropna().sort_values("date")


def backup_prices(ticker: str, start: str) -> tuple[pd.DataFrame, str]:
    try:
        return fetch_history_stooq(ticker, start), "stooq"
    except Exception as err:
        print(f"  Stooq failed for {ticker} ({err}); trying Yahoo.")
    return fetch_history_yahoo(ticker), "yahoo"


PUBLIC_API = "https://api.public.com"
_public_token: str | None = None
_public_failures = 0


def public_token() -> str | None:
    """A short-lived access token made from the PUBLIC_API_SECRET_KEY secret (None without it)."""
    global _public_token
    secret = os.environ.get("PUBLIC_API_SECRET_KEY", "").strip()
    if not secret:
        return None
    if _public_token is None:
        r = requests.post(f"{PUBLIC_API}/userapiauthservice/personal/access-tokens",
                          json={"validityInMinutes": 120, "secret": secret}, timeout=30)
        r.raise_for_status()
        _public_token = r.json()["accessToken"]
    return _public_token


def fetch_history_public(ticker: str) -> pd.DataFrame:
    """Ten years of bars from Public.com's market data, plus the last regular-session close."""
    token = public_token()
    r = requests.get(f"{PUBLIC_API}/userapigateway/historicdata/EQUITY/{ticker.replace('-', '.')}/TEN_YEARS",
                     headers={"Authorization": f"Bearer {token}"}, timeout=30)
    r.raise_for_status()
    j = r.json()
    bars = (j.get("regularMarket") or {}).get("bars") or []
    out = pd.DataFrame({"ticker": ticker,
                        "date": pd.to_datetime([b["timestamp"] for b in bars], utc=True).tz_convert(None).normalize(),
                        "close": pd.to_numeric([b["close"] for b in bars], errors="coerce")})
    # The ten-year view has coarse bars; the one-week view gives the latest sessions.
    w = requests.get(f"{PUBLIC_API}/userapigateway/historicdata/EQUITY/{ticker.replace('-', '.')}/WEEK",
                     params={"tradingSessionToggle": "REGULAR_HOURS"},
                     headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if w.ok:
        wj = w.json()
        wb = (wj.get("regularMarket") or {}).get("bars") or []
        if wb:
            wk = pd.DataFrame({"ts": pd.to_datetime([b["timestamp"] for b in wb], utc=True)
                                    .tz_convert("America/New_York").tz_localize(None),
                               "close": pd.to_numeric([b["close"] for b in wb], errors="coerce")}).dropna()
            # Today's bars are a session in progress, not a close: leave them to the live quote.
            now_ny = pd.Timestamp.now(tz="America/New_York").tz_localize(None)
            if now_ny.hour < 16:
                wk = wk[wk["ts"].dt.normalize() < now_ny.normalize()]
            wk = wk.assign(date=wk["ts"].dt.normalize()).groupby("date")["close"].last().reset_index()
            out = pd.concat([out, wk.assign(ticker=ticker)[["ticker", "date", "close"]]])
        if os.environ.get("PUBLIC_DEBUG"):
            print("  Public WEEK keys:", list(wj)[:12], "bars:", len(wb))
    last = j.get("lastRegularTradingSessionClose") or {}
    if last.get("close") and last.get("closeDate"):
        out = pd.concat([out, pd.DataFrame({"ticker": [ticker], "date": [pd.to_datetime(str(last["closeDate"])[:10])],
                                            "close": [float(last["close"])]})])
    out = out.dropna().drop_duplicates("date", keep="last").sort_values("date")
    if out.empty:
        raise RuntimeError(f"Public returned no prices for {ticker}")
    return out


_public_account: str | None = None


def fetch_quote_public(symbol: str) -> dict | None:
    """Latest trade from Public.com's quotes: {"price", "date", "time", "status"}, or None."""
    global _public_account
    try:
        token = public_token()
        if not token:
            return None
        h = {"Authorization": f"Bearer {token}"}
        if _public_account is None:
            a = requests.get(f"{PUBLIC_API}/userapigateway/trading/account", headers=h, timeout=20).json()
            _public_account = (a.get("accounts") or [{}])[0].get("accountId")
        r = requests.post(f"{PUBLIC_API}/userapigateway/marketdata/{_public_account}/quotes", headers=h, timeout=20,
                          json={"instruments": [{"symbol": symbol.replace("-", "."), "type": "EQUITY"}]})
        q = ((r.json() or {}).get("quotes") or [{}])[0]
        price = q.get("last")
        stamp = q.get("lastTimestamp") or q.get("timestamp")
        if price in (None, "") or not stamp:
            return None
        ts = pd.Timestamp(stamp).tz_convert("America/New_York") if pd.Timestamp(stamp).tzinfo else pd.Timestamp(stamp)
        return {"price": float(price), "date": ts.strftime("%Y-%m-%d"),
                "time": ts.strftime("%-I:%M %p ET"), "status": "live"}
    except Exception:
        return None


def daily_prices(ticker: str, start: str) -> tuple[pd.DataFrame, str]:
    """Closes from Public.com when its key is set, otherwise (or if it fails) from Nasdaq,
    then the backups once Nasdaq stops answering this run."""
    global _nasdaq_failures, _public_failures
    if os.environ.get("PUBLIC_API_SECRET_KEY") and _public_failures < 3:
        try:
            return fetch_history_public(ticker), "public"
        except Exception as err:
            _public_failures += 1
            print(f"  Public.com failed for {ticker} ({str(err)[:120]}); trying Nasdaq.")
    if _nasdaq_failures < NASDAQ_DOWN_AFTER:
        try:
            d = parse_history(ticker, fetch_history(ticker.replace("-", "."), start))
            _nasdaq_failures = 0
            return d, "nasdaq"
        except Exception as err:
            _nasdaq_failures += 1
            print(f"  Nasdaq failed for {ticker} ({err}); using a backup source.")
            if _nasdaq_failures == NASDAQ_DOWN_AFTER:
                print("  Nasdaq is not answering; using backup sources for the rest of this run.")
    return backup_prices(ticker, start)


def fetch_market_cap(symbol: str) -> float | None:
    """Market capitalization from Nasdaq's quote summary, e.g. "776,863,866,541"."""
    url = config.NASDAQ_SUMMARY_URL.format(symbol=symbol)
    payload = request_with_retry("GET", url, params={"assetclass": "stocks"}, headers=config.BROWSER_HEADERS).json()
    try:
        raw = payload["data"]["summaryData"]["MarketCap"]["value"]
        return float(str(raw).replace("$", "").replace(",", ""))
    except (KeyError, TypeError, ValueError):
        return None


def fetch_quote(symbol: str) -> dict | None:
    """Latest trade: {"price", "date", "time", "status"}, or None if Nasdaq does not answer.
    One quick attempt only: a missing quote just means the last close is used."""
    try:
        r = requests.get(config.NASDAQ_QUOTE_URL.format(symbol=symbol), params={"assetclass": "stocks"},
                         headers=config.BROWSER_HEADERS, timeout=20)
        if r.status_code != 200:
            return None
        data = (r.json() or {}).get("data") or {}
        primary = data.get("primaryData") or {}
        return parse_quote(primary.get("lastSalePrice"), primary.get("lastTradeTimestamp"), data.get("marketStatus"))
    except Exception:
        return None


def parse_quote(price: str | None, stamp: str | None, status: str | None) -> dict | None:
    """'$95.70' and 'Dec 7, 2026 12:35 PM ET' (or just 'Dec 4, 2026' when closed)."""
    if not price or not stamp:
        return None
    try:
        value = float(str(price).replace("$", "").replace(",", ""))
    except ValueError:
        return None
    m = re.search(r"([A-Z][a-z]{2})\s+(\d{1,2}),\s+(\d{4})", stamp)
    if not m or value <= 0:
        return None
    day = datetime.strptime(" ".join(m.groups()), "%b %d %Y").strftime("%Y-%m-%d")
    t = re.search(r"\d{1,2}:\d{2}\s*[AP]M(\s*ET)?", stamp)
    return {"price": value, "date": day, "time": t.group(0).strip() if t else "", "status": status or ""}


def latest_price(daily: pd.DataFrame, quote: dict | None) -> dict:
    """The newer of the last official close and the last trade."""
    last = daily.iloc[-1]
    close_day = last["date"].strftime("%Y-%m-%d")
    if quote and quote["date"] > close_day:
        as_of = f"{quote['date']} {quote['time']}".strip()
        return {"date": quote["date"], "close": quote["price"], "source": "last trade", "as_of": as_of}
    return {"date": close_day, "close": float(last["close"]), "source": "close", "as_of": f"{close_day} close"}


def parse_history(ticker: str, payload: dict) -> pd.DataFrame:
    """Nasdaq rows look like {"date": "12/04/2026", "close": "$95.72", ...}."""
    try:
        rows = payload["data"]["tradesTable"]["rows"]
    except (KeyError, TypeError):
        raise RuntimeError(f"Unexpected Nasdaq response for {ticker}: {str(payload)[:200]}")
    df = pd.DataFrame(rows or [])
    if df.empty:
        raise RuntimeError(f"Nasdaq returned no prices for {ticker}")
    out = pd.DataFrame({
        "ticker": ticker,
        "date": pd.to_datetime(df["date"], format="%m/%d/%Y"),
        "close": pd.to_numeric(df["close"].astype(str).str.replace(r"[$,]", "", regex=True), errors="coerce"),
    }).dropna().sort_values("date")
    return out


def weekly(daily: pd.DataFrame) -> pd.DataFrame:
    """Last close of each week (weeks end on Friday), dated by the actual trading day."""
    d = daily.copy()
    d["week"] = d["date"].dt.to_period("W-FRI")
    w = d.groupby("week").tail(1)[["ticker", "date", "close"]]
    return w


def main() -> int:
    start = f"{datetime.now(timezone.utc).year - config.PRICE_YEARS}-01-01"
    old_weekly = read_csv_or_none(config.PRICES_RAW_FILE)
    old_latest = read_csv_or_none(config.LATEST_PRICE_FILE)
    weekly_frames, latest_rows, failed = [], [], []
    for ticker in config.WATCHLIST:
        try:
            daily, source = daily_prices(ticker, start)
            wk = weekly(daily)
            if source == "public" and old_weekly is not None:
                # Public's ten-year view is monthly; keep the stored weekly history and add
                # only the weeks after it, so the 10-year chart stays weekly.
                ow = old_weekly[old_weekly["ticker"] == ticker].assign(date=lambda x: pd.to_datetime(x["date"]))
                if len(ow):
                    wk = pd.concat([ow, wk[wk["date"] > ow["date"].max()]], ignore_index=True)
            weekly_frames.append(wk)
            symbol = ticker.replace("-", ".")
            cap, quote = None, None
            if source == "nasdaq":
                try:
                    cap = fetch_market_cap(symbol)
                except Exception:
                    cap = None
                quote = fetch_quote(symbol)
            elif source == "public":
                quote = fetch_quote_public(symbol)
            if cap is None and old_latest is not None and "market_cap" in old_latest:
                prev = old_latest.loc[old_latest["ticker"] == ticker, "market_cap"].dropna()
                cap = float(prev.iloc[0]) if len(prev) else None   # keep the last known value
            latest_rows.append({"ticker": ticker, **latest_price(daily, quote), "market_cap": cap})
        except Exception as err:
            print(f"Warning: {ticker} prices failed: {err}")
            failed.append(ticker)
            if old_weekly is not None:
                weekly_frames.append(old_weekly[old_weekly["ticker"] == ticker].assign(date=lambda x: pd.to_datetime(x["date"])))
            if old_latest is not None:
                latest_rows += old_latest[old_latest["ticker"] == ticker].to_dict("records")
        time.sleep(0.5)
    if not weekly_frames:
        print("No prices collected.")
        return 1
    w = pd.concat(weekly_frames, ignore_index=True)
    w["date"] = pd.to_datetime(w["date"]).dt.strftime("%Y-%m-%d")
    latest = pd.DataFrame(latest_rows)
    latest["date"] = pd.to_datetime(latest["date"]).dt.strftime("%Y-%m-%d")
    write_csv_if_changed(w.sort_values(["ticker", "date"]), config.PRICES_RAW_FILE)
    if write_csv_if_changed(latest.sort_values("ticker"), config.LATEST_PRICE_FILE):
        update_metadata("prices", latest["date"].max())
    print(f"Prices through {latest['date'].max()} for {len(latest)} tickers.")
    if failed:
        print(f"Could not update: {', '.join(failed)}")
    return 1 if len(failed) == len(config.WATCHLIST) else 0


if __name__ == "__main__":
    sys.exit(main())
