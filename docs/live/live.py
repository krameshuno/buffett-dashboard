"""Analyze any company that files with the SEC, on demand (the dashboard's search box).

Watchlist companies come from the daily data files. Any other ticker is fetched when it is
searched: the company's 10-K figures from the SEC and its prices from Nasdaq, then the same
tag selection, split fixes, Buffett tests, and valuation as the daily pipeline.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import pandas as pd
import requests

import buffett
import collect_fundamentals
import collect_prices
import config
import process
import sec


class NotCovered(Exception):
    """The ticker cannot be analyzed; the message says why in plain language."""


def _get_json(url: str) -> dict:
    """One quick request (one retry on a server error), so a bad ticker fails fast."""
    for attempt in range(2):
        r = requests.get(url, headers=sec.headers(), timeout=30)
        if r.status_code == 404:
            raise NotCovered("the SEC has no 10-K financial statements for it. Funds, ETFs, and many "
                             "foreign companies file other reports, which the Buffett tests cannot use.")
        if r.status_code in (429, 500, 502, 503, 504) and attempt == 0:
            time.sleep(1.5)
            continue
        r.raise_for_status()
        return r.json()
    raise NotCovered("The SEC did not answer; try again in a minute.")


def ticker_list(listing: pd.DataFrame | None = None) -> pd.DataFrame:
    """Every ticker the SEC lists (ticker, cik, name)."""
    if listing is not None and not listing.empty:
        return listing
    m = sec.ticker_map(_get_json(config.SEC_TICKERS_URL))
    return pd.DataFrame([{"ticker": t, "cik": c, "name": n} for t, (c, n) in m.items()]).sort_values("ticker")


def analyze(ticker: str, market_now: pd.DataFrame | None, listing: pd.DataFrame | None = None) -> dict:
    """Everything the dashboard shows for one company: valuation row, tests, annual table, prices."""
    ticker = ticker.strip().upper()
    lst = ticker_list(listing)
    hit = lst[lst["ticker"].str.upper() == ticker]
    if hit.empty:
        raise NotCovered(f"{ticker} is not in the SEC's list of company tickers.")
    cik = int(hit["cik"].iloc[0])

    subs = _get_json(config.SEC_SUBMISSIONS_URL.format(cik=cik))
    sic = int(subs["sic"]) if str(subs.get("sic", "")).isdigit() else None
    name = subs.get("name") or hit["name"].iloc[0]
    first_year = datetime.now(timezone.utc).year - config.FISCAL_YEARS - 1
    payload = _get_json(config.SEC_FACTS_URL.format(cik=cik))
    facts = sec.extract_annual(ticker, payload, first_year)
    if facts.empty or facts[facts["concept"] == "net_income"].empty:
        raise NotCovered(f"{name} has no annual 10-K figures. Foreign companies file 20-F reports and "
                         "funds and ETFs file other forms; the Buffett tests need 10-K statements.")

    start = f"{datetime.now(timezone.utc).year - config.PRICE_YEARS}-01-01"
    symbol = ticker.replace("-", ".")
    try:
        daily, source = collect_prices.daily_prices(ticker, start)    # Public.com first, then Nasdaq
    except Exception as err:
        raise NotCovered(f"No price history for {ticker} from Public.com or Nasdaq ({err}).") from err
    cap, quote = None, None
    if source == "nasdaq":
        try:
            cap = collect_prices.fetch_market_cap(symbol)
        except Exception:
            cap = None
        quote = collect_prices.fetch_quote(symbol)
    elif source == "public":
        quote = collect_prices.fetch_quote_public(symbol)
    weekly = collect_prices.weekly(daily)
    now = collect_prices.latest_price(daily, quote)
    recent_facts = sec.extract_recent(ticker, payload, f"{first_year + config.FISCAL_YEARS - config.RECENT_YEARS}-01-01")
    allf = pd.concat([facts, recent_facts], ignore_index=True) if not recent_facts.empty else facts
    d = process.company_table(ticker, allf, weekly, now["close"], cap)
    if d.empty or d["net_income"].notna().sum() < 3:
        raise NotCovered(f"{name} has fewer than three years of annual figures, too few for the Buffett tests.")
    d = d.sort_values("fy_end").reset_index(drop=True)
    kind = collect_fundamentals.financial_type(sic)
    recent = process.recent_figures(allf, d)
    checks, row = buffett.assess(ticker, name.title() if name.isupper() else name, kind,
                                 subs.get("sicDescription", ""), d, now["close"], now["as_of"], market_now, recent)
    return {"valuation": row, "recent": recent, "checks": pd.DataFrame([c.__dict__ for c in checks]), "annual": d,
            "prices": weekly.assign(date=pd.to_datetime(weekly["date"]))}
