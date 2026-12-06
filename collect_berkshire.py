"""Collect Berkshire Hathaway's stock holdings from its quarterly 13F filings with the SEC.

Every quarter, investment managers like Berkshire file a 13F listing the U.S.-listed stocks
they hold at quarter end (shares and market value), within 45 days. The filings have been
machine-readable XML since mid-2013. This script reads every Berkshire 13F since then,
including amendments (Berkshire sometimes keeps a purchase confidential for a while and
discloses it later in an amended filing), and writes:

    data/raw/berkshire_13f.csv     one row per filing per stock: shares and value in dollars
    data/raw/cusip_tickers.csv     the ticker for each security ID (CUSIP) in the filings

Only filings not already on file are downloaded, so a normal run makes one request.

Run:  SEC_USER_AGENT="Your Name you@example.com" python collect_berkshire.py
"""

from __future__ import annotations

import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pandas as pd
import requests

import config
import sec
from pipeline_utils import read_csv_or_none, update_metadata, write_csv_if_changed

RAW_COLUMNS = ["period", "accession", "filed", "form", "amendment_type", "cusip", "issuer",
               "title_of_class", "shares", "value"]

# Module attributes so tests can swap in fake downloads.
get_json = sec.get_json


def get_text(url: str) -> str:
    r = requests.get(url, headers=sec.headers(), timeout=60)
    r.raise_for_status()
    time.sleep(config.SEC_PAUSE)
    return r.text


def list_filings(subs: dict) -> pd.DataFrame:
    """Every 13F-HR and 13F-HR/A in the submissions JSON (recent filings plus older pages)."""
    pages = [subs["filings"]["recent"]]
    for f in subs["filings"].get("files", []):
        pages.append(get_json(config.SEC_SUBMISSIONS_PAGE_URL.format(name=f["name"])))
    rows = []
    for p in pages:
        for form, accn, period, filed in zip(p["form"], p["accessionNumber"], p["reportDate"], p["filingDate"]):
            if form in ("13F-HR", "13F-HR/A") and period >= config.BERKSHIRE_FIRST_PERIOD:
                rows.append({"form": form, "accession": accn, "period": period, "filed": filed})
    return pd.DataFrame(rows, columns=["form", "accession", "period", "filed"]).drop_duplicates("accession")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_info_table(xml_text: str) -> list[dict]:
    """Rows of a 13F information table: issuer, class, CUSIP, value, shares, put/call."""
    root = ET.fromstring(xml_text.encode())
    out = []
    for node in root.iter():
        if _local(node.tag) != "infoTable":
            continue
        rec = {}
        for child in node.iter():
            rec[_local(child.tag)] = (child.text or "").strip()
        out.append({
            "issuer": rec.get("nameOfIssuer", ""), "title_of_class": rec.get("titleOfClass", ""),
            "cusip": rec.get("cusip", "").upper(), "value": float(rec.get("value") or 0),
            "shares": float(rec.get("sshPrnamt") or 0), "share_type": rec.get("sshPrnamtType", ""),
            "put_call": rec.get("putCall", ""),
        })
    return out


def amendment_type(primary_xml: str) -> str:
    m = re.search(r"<(?:\w+:)?amendmentType>\s*([^<]+?)\s*<", primary_xml)
    return m.group(1).upper() if m else ""


def read_filing(cik: int, row: dict) -> pd.DataFrame:
    folder = config.SEC_ARCHIVE_URL.format(cik=cik, accn=row["accession"].replace("-", ""))
    items = get_json(folder + "index.json")["directory"]["item"]
    xmls = [i["name"] for i in items if i["name"].lower().endswith(".xml")]
    primary = next((n for n in xmls if n.lower() == "primary_doc.xml"), None)
    amend = amendment_type(get_text(folder + primary)) if primary and row["form"].endswith("/A") else ""
    table = []
    for name in (n for n in xmls if n != primary):
        text = get_text(folder + name)
        if "informationTable" in text or "infoTable" in text:
            table = parse_info_table(text)
            break
    df = pd.DataFrame(table)
    if df.empty:
        return pd.DataFrame(columns=RAW_COLUMNS)
    # Stocks only (no options, no bonds); add up the rows each Berkshire subsidiary reports.
    df = df[(df["share_type"].str.upper() == "SH") & (df["put_call"] == "")]
    # Values were in thousands of dollars until the SEC switched to whole dollars in January 2023.
    if row["filed"] < "2023-01-03":
        df["value"] = df["value"] * 1000
    g = df.groupby("cusip", as_index=False).agg(issuer=("issuer", "first"), title_of_class=("title_of_class", "first"),
                                                 shares=("shares", "sum"), value=("value", "sum"))
    for k in ("period", "accession", "filed", "form"):
        g[k] = row[k]
    g["amendment_type"] = amend
    return g[RAW_COLUMNS]


# ---------------------------------------------------------------------------
# Tickers for each CUSIP
# ---------------------------------------------------------------------------
def openfigi_tickers(cusips: list[str]) -> dict[str, str]:
    """Look up tickers with OpenFIGI's free mapping service (10 IDs per request without a key)."""
    found = {}
    for i in range(0, len(cusips), 10):
        jobs = [{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in cusips[i:i + 10]]
        try:
            r = requests.post(config.OPENFIGI_URL, json=jobs, timeout=30,
                              headers={"Content-Type": "application/json"})
            if r.status_code == 429:                    # rate limit: wait a minute, try once more
                time.sleep(61)
                r = requests.post(config.OPENFIGI_URL, json=jobs, timeout=30,
                                  headers={"Content-Type": "application/json"})
            if r.status_code != 200:
                print(f"Warning: OpenFIGI returned HTTP {r.status_code}")
                break
            for c, res in zip(cusips[i:i + 10], r.json()):
                data = res.get("data") or []
                if data and data[0].get("ticker"):
                    found[c] = data[0]["ticker"].replace("/", "-")
        except Exception as err:
            print(f"Warning: OpenFIGI lookup failed: {err}")
            break
        time.sleep(2.6)                            # stay under 25 requests a minute
    return found


def _norm(name: str) -> str:
    name = re.sub(r"[^A-Z0-9 ]", " ", name.upper())
    stop = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LIMITED", "PLC", "THE", "NEW", "DEL", "DE", "COM", "HLDGS",
            "HOLDINGS", "GROUP", "CL", "A", "B", "N", "V", "SA", "AG"}
    return " ".join(w for w in name.split() if w not in stop)


def name_tickers(issuers: dict[str, str], listing: pd.DataFrame | None) -> dict[str, str]:
    """Fallback: match the 13F issuer name to the SEC's company names."""
    if listing is None or listing.empty:
        return {}
    names = {}
    for r in listing.itertuples():
        names.setdefault(_norm(str(r.name)), r.ticker)
    return {c: names[_norm(n)] for c, n in issuers.items() if _norm(n) in names}


def main() -> int:
    cik = config.BERKSHIRE_CIK
    raw = read_csv_or_none(config.BERKSHIRE_RAW_FILE, dtype={"cusip": str})
    have = set() if raw is None else set(raw["accession"])
    filings = list_filings(get_json(config.SEC_SUBMISSIONS_URL.format(cik=cik)))
    todo = filings[~filings["accession"].isin(have)].sort_values("filed")
    frames, failed = [], []
    for row in todo.to_dict("records"):
        try:
            frames.append(read_filing(cik, row))
        except Exception as err:
            print(f"Warning: 13F {row['accession']} ({row['period']}) failed: {err}")
            failed.append(row["accession"])
    if frames:
        new = pd.concat(frames, ignore_index=True)
        combined = pd.concat([raw, new], ignore_index=True) if raw is not None else new
        combined = combined.sort_values(["period", "filed", "accession", "cusip"]).reset_index(drop=True)
        if write_csv_if_changed(combined[RAW_COLUMNS], config.BERKSHIRE_RAW_FILE):
            update_metadata("berkshire", combined["period"].max())
        print(f"Read {len(frames)} new 13F filing(s); latest quarter {combined['period'].max()}.")
        raw = combined
    else:
        print(f"No new 13F filings (latest quarter {raw['period'].max() if raw is not None else 'none'}).")

    # Tickers for any security ID not mapped yet.
    if raw is not None and not raw.empty:
        mapping = read_csv_or_none(config.CUSIP_TICKERS_FILE, dtype={"cusip": str})
        known = {} if mapping is None else dict(zip(mapping["cusip"], mapping["ticker"].fillna("")))
        latest_names = raw.sort_values("period").groupby("cusip")["issuer"].last().to_dict()
        # Look up new securities, and try again for recent holdings still without a ticker.
        cutoff = sorted(raw["period"].unique())[-8:][0]          # the last eight quarters
        recent = set(raw[raw["period"] >= cutoff]["cusip"])
        missing = [c for c in latest_names if c not in known or (not known.get(c) and c in recent)]
        if missing:
            found = openfigi_tickers(missing)
            rest = {c: latest_names[c] for c in missing if c not in found}
            found.update(name_tickers(rest, read_csv_or_none(config.SEC_TICKERS_FILE)))
            rows = [{"cusip": c, "ticker": found.get(c, "")} for c in missing]
            keep = mapping[~mapping["cusip"].isin(missing)] if mapping is not None else None
            out = pd.concat([keep, pd.DataFrame(rows)], ignore_index=True) if keep is not None else pd.DataFrame(rows)
            write_csv_if_changed(out.sort_values("cusip"), config.CUSIP_TICKERS_FILE)
            print(f"Tickers found for {sum(1 for c in missing if found.get(c))} of {len(missing)} new securities.")
    return 1 if failed and not frames else 0


if __name__ == "__main__":
    sys.exit(main())
