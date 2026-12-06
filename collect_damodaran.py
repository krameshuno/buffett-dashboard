"""Collect Aswath Damodaran's published valuation inputs (NYU Stern, free to download).

    damodaran_erp.csv          his implied equity risk premium for the S&P 500 (updated monthly)
                               and the Treasury rate he measures it against
    damodaran_industries.csv   by industry: unlevered beta (corrected for cash), pre-tax operating
                               margin, sales to invested capital, cost of capital (updated each January)
    damodaran_tickers.csv      which of his industries each U.S. company belongs to
    damodaran_ratings.csv      his table linking interest coverage to a bond rating and default spread

The industry files change once a year, so they are downloaded again only after
DAMODARAN_REFRESH_DAYS; the risk premium is checked every run (one small request).

Run:  python collect_damodaran.py
"""

from __future__ import annotations

import io
import re
import sys
from datetime import datetime, timezone

import pandas as pd
import requests

import config
from pipeline_utils import read_csv_or_none, update_metadata, write_csv_if_changed

HEADERS = {"User-Agent": "buffett-dashboard (github.com/krameshuno/buffett-dashboard) research use"}


def fetch(url: str) -> bytes:
    r = requests.get(url, headers=HEADERS, timeout=90)
    r.raise_for_status()
    return r.content


# ---------------------------------------------------------------------------
# Implied equity risk premium
# ---------------------------------------------------------------------------
def parse_erp(html: str) -> dict | None:
    """'Implied ERP on December 1, 2026= 4.62% (Trailing 12 month, with adjusted payout); ...
    (with the US treasury rate at 4.96%)'. The first figure is his headline estimate."""
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"&nbsp;|\s+", " ", text)
    m = re.search(r"Implied ERP on ([A-Z][a-z]+ \d{1,2}, ?\d{4})\s*=\s*([\d.]+)\s*%", text)
    if not m:
        return None
    date = datetime.strptime(m.group(1).replace(", ", ",").replace(",", ", "), "%B %d, %Y").strftime("%Y-%m-%d")
    rf = re.search(r"treasury (?:bond )?rate[^0-9%]{0,40}([\d.]+)\s*%", text[m.start():m.start() + 600], re.I)
    return {"date": date, "erp": float(m.group(2)), "riskfree": float(rf.group(1)) if rf else None}


# ---------------------------------------------------------------------------
# Industry spreadsheets
# ---------------------------------------------------------------------------
def find_table(content: bytes, must_have: str) -> pd.DataFrame:
    """The table whose header row contains `must_have`, from any sheet of the workbook."""
    sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None)
    for df in sheets.values():
        for i in range(min(len(df), 40)):
            row = [str(x).strip() for x in df.iloc[i].tolist()]
            if any(must_have.lower() == c.lower() for c in row):
                table = df.iloc[i + 1:].copy()
                table.columns = [re.sub(r"\s+", " ", c) for c in row]
                return table.dropna(how="all")
    raise ValueError(f"No table with a '{must_have}' column")


def pick(columns, *needles, avoid=()) -> str | None:
    for c in columns:
        low = c.lower()
        if all(n in low for n in needles) and not any(a in low for a in avoid):
            return c
    return None


def to_pct(series: pd.Series) -> pd.Series:
    """Percent values: his files store 0.1234 for 12.34%."""
    s = pd.to_numeric(series, errors="coerce")
    return s * 100 if s.dropna().abs().median() < 1.5 else s


def download_first(names: list[str]) -> bytes:
    last = None
    for name in names:
        try:
            return fetch(config.DAMODARAN_DATA_URL.format(name=name))
        except Exception as err:
            last = err
    raise RuntimeError(f"Could not download {names}: {last}")


def industries() -> pd.DataFrame:
    tables = {}
    for key in ("betas", "margin", "capex", "wacc"):
        t = find_table(download_first(config.DAMODARAN_FILES[key]), "Industry Name")
        tables[key] = t.set_index("Industry Name")
    b, m, c, w = tables["betas"], tables["margin"], tables["capex"], tables["wacc"]
    cols = {
        "unlevered_beta": (b, pick(b.columns, "unlevered beta", "corrected for cash")),
        "beta": (b, pick(b.columns, "beta", avoid=("unlevered", "hilo", "corrected"))),
        "pretax_margin": (m, pick(m.columns, "pre-tax", "unadjusted", "operating margin")
                          or pick(m.columns, "pre-tax", "operating margin", avoid=("lease", "r&d"))),
        "sales_to_capital": (c, pick(c.columns, "sales", "invested capital")),
        "cost_of_capital": (w, pick(w.columns, "cost of capital")),
    }
    missing = [k for k, (_, col) in cols.items() if col is None]
    if missing:
        raise ValueError(f"Columns not found: {missing}")
    out = pd.DataFrame({"industry": b.index.astype(str).str.strip()})
    out = out[out["industry"].str.len() > 0].drop_duplicates("industry").set_index("industry")
    for key, (tab, col) in cols.items():
        vals = tab[col]
        vals.index = vals.index.astype(str).str.strip()
        vals = vals[~vals.index.duplicated()]
        out[key] = pd.to_numeric(vals.reindex(out.index), errors="coerce")
    out["pretax_margin"] = to_pct(out["pretax_margin"])
    out["cost_of_capital"] = to_pct(out["cost_of_capital"])
    out = out.dropna(subset=["unlevered_beta"]).reset_index()
    return out[~out["industry"].str.lower().isin(["nan", "industry name"])]


def ticker_industries() -> pd.DataFrame:
    t = find_table(download_first(config.DAMODARAN_FILES["indname"]), "Industry Group")
    tick_col = pick(t.columns, "ticker")
    country = pick(t.columns, "country")
    t = t[[c for c in (tick_col, "Industry Group", country) if c]].dropna(subset=[tick_col])
    if country:
        t = t[t[country].astype(str).str.contains("United States", case=False)]
    t["ticker"] = t[tick_col].astype(str).str.split(":").str[-1].str.strip().str.upper().str.replace(".", "-", regex=False)
    return t.rename(columns={"Industry Group": "industry"})[["ticker", "industry"]].drop_duplicates("ticker")


def rating_table() -> pd.DataFrame:
    """His interest-coverage table for large non-financial firms: coverage band -> rating, spread."""
    sheets = pd.read_excel(io.BytesIO(fetch(config.DAMODARAN_RATINGS_URL)), sheet_name=None, header=None)
    sp = r"(AAA|AA|A\+|A|A-|BBB|BB\+|BB|B\+|B|B-|CCC|CC|C|D)"
    rating_re = re.compile(rf"^(?:{sp}(?:/[A-Za-z0-9]+)?|[A-Za-z0-9]+/{sp})$")       # "AAA" or "Aaa/AAA"
    for df in sheets.values():
        rows = []
        for r in df.itertuples(index=False):
            vals = list(r)
            nums = [(i, v) for i, v in enumerate(vals) if isinstance(v, (int, float)) and pd.notna(v)]
            rating = next((str(v).strip() for v in vals if isinstance(v, str) and rating_re.match(str(v).strip())), None)
            if rating and len(nums) >= 3:
                lo, hi, spread = nums[0][1], nums[1][1], nums[-1][1]
                m = rating_re.match(rating)
                rows.append({"coverage_low": lo, "coverage_high": hi, "rating": m.group(1) or m.group(2),
                             "spread": spread * 100 if spread < 0.5 else spread})
            elif rows:
                break                      # the first block is the large-firm table
        if len(rows) >= 10:
            return pd.DataFrame(rows)
    raise ValueError("Rating table not found")


def stale(path, key: str, days: int) -> bool:
    """True if the file is missing or was last downloaded more than `days` ago (the date is kept
    in metadata.json: file times are reset by every checkout)."""
    if not path.exists() or not config.METADATA_FILE.exists():
        return True
    import json
    checked = json.loads(config.METADATA_FILE.read_text()).get(key, {}).get("latest_period")
    if not checked:
        return True
    return (datetime.now(timezone.utc).date() - datetime.fromisoformat(checked).date()).days > days


def main() -> int:
    ok = True
    try:
        erp = parse_erp(fetch(config.DAMODARAN_HOME_URL).decode("utf-8", "ignore"))
        if erp:
            old = read_csv_or_none(config.DAMODARAN_ERP_RAW_FILE)
            new = pd.DataFrame([erp])
            combined = pd.concat([old, new], ignore_index=True).drop_duplicates("date", keep="last") if old is not None else new
            if write_csv_if_changed(combined.sort_values("date"), config.DAMODARAN_ERP_RAW_FILE):
                update_metadata("damodaran_erp", erp["date"])
            print(f"Implied ERP on {erp['date']}: {erp['erp']}% (Treasury rate {erp['riskfree']}%).")
        else:
            print("Warning: implied ERP not found on Damodaran's home page.")
    except Exception as err:
        print(f"Warning: implied ERP download failed: {err}")

    # The industry files only change in January; a recent copy is reused.
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for path, build, label, key in (
            (config.DAMODARAN_INDUSTRY_FILE, industries, "industries", "damodaran_industries"),
            (config.DAMODARAN_TICKERS_FILE, ticker_industries, "company-industry map", "damodaran_tickers"),
            (config.DAMODARAN_RATINGS_FILE, rating_table, "rating table", "damodaran_ratings")):
        if not stale(path, key, config.DAMODARAN_REFRESH_DAYS):
            continue
        try:
            df = build()
            write_csv_if_changed(df, path)
            update_metadata(key, today)
            print(f"Damodaran {label}: {len(df)} rows.")
        except Exception as err:
            # An older copy is still usable, and the rating table has a built-in fallback.
            ok = ok and (path.exists() or key == "damodaran_ratings")
            print(f"Warning: Damodaran {label} failed: {err}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
