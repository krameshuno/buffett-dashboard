"""Optional NRP-managed Milvus vector database sync for Buffett dashboard data.

Note: buffett-dashboard stores its processed dataset in git CSVs under data/
(rather than a Firebase store.py). This script mirrors that complete processed
dataset — market indicators, stock valuations, Buffett/Graham/Damodaran tests,
recent financials, dividends, and Berkshire 13F holdings — into an NRP-managed
Milvus collection.

Environment variables (GitHub Secrets or local .env):
    MILVUS_URI         optional, default: https://milvus.nrp-nautilus.io:50051
    MILVUS_USER        NRP Milvus username (required to sync)
    MILVUS_PASSWORD    NRP Milvus password (required to sync; generate in NRP portal)
    MILVUS_DB          optional, Milvus database name (group dashes -> underscores)
    MILVUS_COLLECTION  optional, default: buffett_dashboard
    NRP_API_KEY        NRP LLM API key for /embeddings (required to sync)
    NRP_BASE_URL       optional, default: https://ellm.nrp-nautilus.io/v1
    NRP_EMBED_MODEL    optional; auto-discovers an embedding model from /models if unset

Without MILVUS_USER, MILVUS_PASSWORD, and NRP_API_KEY, this script prints a short
skip message and exits 0 so workflows and local runs are never affected.

Usage:
    python milvus_sync.py             # embed and upsert all records into Milvus
    python milvus_sync.py --dry-run   # build and inspect records locally (no network)
    python milvus_sync.py --limit 10  # upsert only the first 10 records (smoke test)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"

DEFAULT_MILVUS_URI = "https://milvus.nrp-nautilus.io:50051"
DEFAULT_COLLECTION = "buffett_dashboard"
DEFAULT_NRP_BASE = "https://ellm.nrp-nautilus.io/v1"
BATCH_SIZE = 32
MAX_TEXT_LEN = 7500


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    if isinstance(val, float) and pd.isna(val):
        return default
    s = str(val).strip()
    return s if s and s.lower() != "nan" else default


def _clean_float(val: Any) -> float | None:
    try:
        if val is None or (isinstance(val, float) and pd.isna(val)):
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


def _fmt_num(val: Any, prefix: str = "", suffix: str = "", decimals: int = 2) -> str:
    num = _clean_float(val)
    if num is None:
        return "n/a"
    return f"{prefix}{num:,.{decimals}f}{suffix}"


def _fmt_billions(val: Any) -> str:
    num = _clean_float(val)
    if num is None:
        return "n/a"
    if abs(num) >= 1e9:
        return f"${num / 1e9:,.2f}B"
    if abs(num) >= 1e6:
        return f"${num / 1e6:,.1f}M"
    return f"${num:,.0f}"


def _doc_id(prefix: str, *parts: str) -> str:
    raw = "|".join([prefix, *parts])
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def _truncate(text: str, limit: int = MAX_TEXT_LEN) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _make_record(
    rec_id: str,
    ticker: str,
    kind: str,
    sector: str,
    as_of: str,
    text: str,
) -> dict[str, Any]:
    return {
        "id": rec_id[:128],
        "ticker": _clean_str(ticker).upper()[:16],
        "kind": _clean_str(kind)[:48],
        "sector": _clean_str(sector)[:64],
        "as_of": _clean_str(as_of)[:40],
        "text": _truncate(text.strip()),
    }


def _load_csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path, low_memory=False)


def build_records() -> list[dict[str, Any]]:
    """Build deterministic semantic records from processed Buffett dashboard data."""
    updated_at = _now_iso()
    records: list[dict[str, Any]] = []

    meta: dict[str, Any] = {}
    meta_path = DATA_DIR / "metadata.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    # 1. Market overview (Buffett indicator, rates, valuation band)
    market_df = _load_csv(PROCESSED_DIR / "market_now.csv")
    if not market_df.empty:
        row = market_df.iloc[-1]
        as_of = _clean_str(row.get("as_of"), updated_at)
        text = (
            f"Market valuation snapshot (as of {as_of}). "
            f"Buffett Indicator: {_fmt_num(row.get('buffett_pct'), suffix='%')} ({_clean_str(row.get('basis'))}), "
            f"official quarter {_clean_str(row.get('official_quarter'))}: {_fmt_num(row.get('official_pct'), suffix='%')}, "
            f"trend: {_fmt_num(row.get('trend_pct'), suffix='%')}. "
            f"Band: {_clean_str(row.get('band'))}. "
            f"Required margin of safety: {_fmt_num(row.get('margin_of_safety'), suffix='%', decimals=0)}. "
            f"10Y Treasury yield: {_fmt_num(row.get('treasury_10y'), suffix='%')} ({_clean_str(row.get('treasury_date'))}). "
            f"AAA corporate bond yield: {_fmt_num(row.get('aaa_yield'), suffix='%')} ({_clean_str(row.get('aaa_date'))})."
        )
        if meta:
            text += f" Metadata updated: {_clean_str(meta.get('updated_at') or meta.get('last_updated'))}."
        records.append(
            _make_record(_doc_id("market", "now"), "", "market_overview", "MARKET", as_of, text)
        )

    # Load dividends summary indexed by ticker
    div_map: dict[str, dict[str, Any]] = {}
    div_df = _load_csv(RAW_DIR / "dividends_summary.csv")
    if not div_df.empty and "ticker" in div_df.columns:
        for _, drow in div_df.iterrows():
            tk = _clean_str(drow.get("ticker")).upper()
            if tk:
                div_map[tk] = drow.to_dict()

    # 2. Ticker valuation, verdict, and dividend overview
    val_df = _load_csv(PROCESSED_DIR / "valuation.csv")
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not val_df.empty and "ticker" in val_df.columns:
        for _, row in val_df.iterrows():
            tk = _clean_str(row.get("ticker")).upper()
            if not tk:
                continue
            name = _clean_str(row.get("name"), tk)
            sector = _clean_str(row.get("sector"))
            price = _clean_float(row.get("price"))
            price_date = _clean_str(row.get("price_date"), updated_at)

            div = div_map.get(tk, {})
            div_text = "Dividend: does not pay or no data."
            if div and bool(div.get("pays_dividend")):
                ann_div = _clean_float(div.get("annualized_dividend"))
                yield_pct = _clean_float(div.get("yield_pct"))
                if yield_pct is None and ann_div is not None and price and price > 0:
                    yield_pct = (ann_div / price) * 100.0
                ex_date = _clean_str(div.get("ex_date"))
                last_paid = _clean_str(div.get("last_paid_date"))
                if not last_paid and ex_date and ex_date <= today_str:
                    last_paid = ex_date
                next_div = ex_date if (ex_date and ex_date > today_str) else "Not available"
                div_text = (
                    f"Dividend: annual {_fmt_num(ann_div, prefix='$')}/share, "
                    f"yield {_fmt_num(yield_pct, suffix='%')}, "
                    f"last dividend date {last_paid or 'n/a'}, "
                    f"next dividend date {next_div} (source: {_clean_str(div.get('source'), 'n/a')})."
                )

            lines = [
                f"{tk} — {name} | Sector: {sector or 'n/a'} | Type: {_clean_str(row.get('financial_type'), 'operating')}",
                f"Price: {_fmt_num(price, prefix='$')} ({price_date}) | Latest FY: {_clean_str(row.get('latest_fy'))}",
                (
                    f"Buffett verdict: {_clean_str(row.get('verdict'))} | "
                    f"Quality: {_clean_str(row.get('quality_passed'))}/{_clean_str(row.get('quality_total'))} "
                    f"({_fmt_num(row.get('quality_pct'), suffix='%', decimals=0)}, grade {_clean_str(row.get('quality_grade'))}) | "
                    f"Valuation grade: {_clean_str(row.get('valuation_grade'))}"
                ),
                (
                    f"Buffett intrinsic value ({_clean_str(row.get('method'))}): "
                    f"Bear {_fmt_num(row.get('iv_bear'), prefix='$')}, "
                    f"Base {_fmt_num(row.get('iv_base'), prefix='$')}, "
                    f"Bull {_fmt_num(row.get('iv_bull'), prefix='$')}, "
                    f"Buy below {_fmt_num(row.get('buy_below'), prefix='$')} "
                    f"(MoS {_fmt_num(row.get('mos'), suffix='%', decimals=0)}, upside {_fmt_num(row.get('upside_pct'), suffix='%')})."
                ),
                (
                    f"Key multiples: P/E {_fmt_num(row.get('pe_now'))}, P/B {_fmt_num(row.get('pb_now'))}, "
                    f"EPS {_fmt_num(row.get('eps_now'), prefix='$')}, BVPS {_fmt_num(row.get('bvps_now'), prefix='$')}, "
                    f"ROE 5y {_fmt_num(row.get('roe5'), suffix='%')}, Payout 5y {_fmt_num(row.get('payout5'), suffix='%')}."
                ),
                (
                    f"Damodaran: value {_fmt_num(row.get('dam_value'), prefix='$')} "
                    f"({_fmt_num(row.get('dam_upside_pct'), suffix='%')} upside, verdict: {_clean_str(row.get('dam_verdict'))}, "
                    f"P10 {_fmt_num(row.get('dam_p10'), prefix='$')}, P90 {_fmt_num(row.get('dam_p90'), prefix='$')}, "
                    f"industry: {_clean_str(row.get('dam_industry'))})."
                ),
                (
                    f"Graham: verdict {_clean_str(row.get('gr_verdict'))}, "
                    f"defensive {_clean_str(row.get('gr_def_passed'))}/{_clean_str(row.get('gr_def_total'))}, "
                    f"enterprising {_clean_str(row.get('gr_ent_passed'))}/{_clean_str(row.get('gr_ent_total'))}, "
                    f"Graham value {_fmt_num(row.get('gr_value'), prefix='$')}, "
                    f"Graham number {_fmt_num(row.get('gr_number'), prefix='$')}."
                ),
                div_text,
            ]
            headline = _clean_str(row.get("headline"))
            notes = _clean_str(row.get("notes"))
            if headline:
                lines.append(f"Headline: {headline}")
            if notes:
                lines.append(f"Notes: {notes}")

            records.append(
                _make_record(
                    _doc_id("val", tk),
                    tk,
                    "ticker_overview",
                    sector,
                    price_date,
                    "\n".join(lines),
                )
            )

    # 3. Buffett quality checks per ticker
    checks_df = _load_csv(PROCESSED_DIR / "checks.csv")
    if not checks_df.empty and "ticker" in checks_df.columns:
        for tk, grp in checks_df.groupby(checks_df["ticker"].astype(str).str.upper().str.strip()):
            if not tk:
                continue
            passed_n = int(grp["passed"].fillna(False).astype(bool).sum()) if "passed" in grp.columns else 0
            lines = [f"{tk} Buffett quality checks ({passed_n}/{len(grp)} passed):"]
            for _, crow in grp.iterrows():
                mark = "PASS" if bool(crow.get("passed")) else "FAIL"
                note = _clean_str(crow.get("note"))
                extra = f" — {note}" if note else ""
                lines.append(
                    f"- [{mark}] {_clean_str(crow.get('group'))} / {_clean_str(crow.get('name'))}: "
                    f"{_clean_str(crow.get('value'))} (rule: {_clean_str(crow.get('rule'))}){extra}"
                )
            records.append(
                _make_record(_doc_id("checks", tk), tk, "ticker_checks", "", updated_at, "\n".join(lines))
            )

    # 4. Recent 5 years of annual financials per ticker
    annual_df = _load_csv(PROCESSED_DIR / "annual.csv")
    if not annual_df.empty and "ticker" in annual_df.columns:
        for tk, grp in annual_df.groupby(annual_df["ticker"].astype(str).str.upper().str.strip()):
            if not tk:
                continue
            recent = grp.sort_values("fiscal_year").tail(5) if "fiscal_year" in grp.columns else grp.tail(5)
            lines = [f"{tk} annual financials (last {len(recent)} fiscal years):"]
            for _, arow in recent.iterrows():
                fy = _clean_str(arow.get("fiscal_year"))
                lines.append(
                    f"- FY{fy}: Revenue {_fmt_billions(arow.get('revenue'))}, "
                    f"Net Income {_fmt_billions(arow.get('net_income'))}, "
                    f"EPS {_fmt_num(arow.get('eps'), prefix='$')}, "
                    f"ROE {_fmt_num(arow.get('roe'), suffix='%')}, "
                    f"ROIC {_fmt_num(arow.get('roic'), suffix='%')}, "
                    f"Op Margin {_fmt_num(arow.get('operating_margin'), suffix='%')}, "
                    f"Net Margin {_fmt_num(arow.get('net_margin'), suffix='%')}, "
                    f"Owner Earnings {_fmt_billions(arow.get('owner_earnings'))}, "
                    f"FCF {_fmt_billions(arow.get('free_cash_flow'))}, "
                    f"Total Debt {_fmt_billions(arow.get('total_debt'))}, "
                    f"DPS {_fmt_num(arow.get('dps'), prefix='$')}."
                )
            records.append(
                _make_record(
                    _doc_id("fin", tk),
                    tk,
                    "ticker_financials",
                    "",
                    _clean_str(recent["fy_end"].iloc[-1]) if "fy_end" in recent.columns else updated_at,
                    "\n".join(lines),
                )
            )

    # 5. Berkshire Hathaway 13F current holdings
    bh_df = _load_csv(PROCESSED_DIR / "berkshire_current.csv")
    if not bh_df.empty:
        top_lines = ["Berkshire Hathaway 13F portfolio summary (top holdings):"]
        for _, hrow in bh_df.sort_values("pct", ascending=False).iterrows():
            tk = _clean_str(hrow.get("ticker")).upper()
            name = _clean_str(hrow.get("name"), tk)
            pct = _fmt_num(hrow.get("pct"), suffix="%")
            val_b = _fmt_billions(hrow.get("value"))
            shares = _clean_float(hrow.get("shares"))
            shares_s = f"{shares:,.0f}" if shares is not None else "n/a"
            action = _clean_str(hrow.get("last_quarter_action"), "No change")
            held_since = _clean_str(hrow.get("held_since"), "n/a")
            q_held = _clean_str(hrow.get("quarters_held"), "n/a")
            trims = _clean_str(hrow.get("trims"), "0")
            adds = _clean_str(hrow.get("adds"), "0")
            text = (
                f"Berkshire Hathaway holding: {tk} — {name}. "
                f"Value: {val_b} ({pct} of 13F portfolio), Shares: {shares_s}. "
                f"Last quarter action: {action}. Held since: {held_since} ({q_held} quarters). "
                f"History: {adds} adds, {trims} trims, "
                f"last trim: {_clean_str(hrow.get('last_trim'), 'none')} "
                f"({_fmt_num(hrow.get('last_trim_pct'), suffix='%')})."
            )
            records.append(
                _make_record(
                    _doc_id("bh", tk or _clean_str(hrow.get("cusip"))),
                    tk,
                    "berkshire_holding",
                    "BERKSHIRE_13F",
                    updated_at,
                    text,
                )
            )
            if len(top_lines) <= 15:
                top_lines.append(f"- {tk or name}: {pct} ({val_b}), {action}")
        records.append(
            _make_record(
                _doc_id("bh_summary", "current"),
                "BRK",
                "berkshire_summary",
                "BERKSHIRE_13F",
                updated_at,
                "\n".join(top_lines),
            )
        )

    # 6. Recent Berkshire 13F changes
    chg_df = _load_csv(PROCESSED_DIR / "berkshire_changes.csv")
    if not chg_df.empty:
        lines = [f"Berkshire Hathaway recent 13F changes ({len(chg_df)} rows, showing latest 40):"]
        for _, crow in chg_df.head(40).iterrows():
            lines.append("- " + ", ".join(f"{k}={_clean_str(v)}" for k, v in crow.items() if _clean_str(v)))
        records.append(
            _make_record(
                _doc_id("bh_changes", "latest"),
                "BRK",
                "berkshire_changes",
                "BERKSHIRE_13F",
                updated_at,
                "\n".join(lines),
            )
        )

    return records


def _discover_embed_model(base_url: str, api_key: str) -> str:
    configured = os.environ.get("NRP_EMBED_MODEL", "").strip()
    if configured:
        return configured
    headers = {"Authorization": f"Bearer {api_key}"}
    resp = requests.get(f"{base_url.rstrip('/')}/models", headers=headers, timeout=20)
    resp.raise_for_status()
    ids = [m.get("id", "") for m in resp.json().get("data", []) if m.get("id")]
    embed_candidates = [m for m in ids if "embed" in m.lower() or "bge" in m.lower() or "nomic" in m.lower()]
    if not embed_candidates:
        raise RuntimeError(
            "Could not auto-discover an embedding model on NRP /models. "
            "Set NRP_EMBED_MODEL explicitly."
        )
    embed_candidates.sort(key=lambda m: (0 if "qwen" in m.lower() else 1, len(m)))
    return embed_candidates[0]


def _embed_batch(base_url: str, api_key: str, model: str, texts: list[str]) -> list[list[float]]:
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {"model": model, "input": texts}
    last_err: Exception | None = None
    for attempt in range(1, 4):
        try:
            resp = requests.post(
                f"{base_url.rstrip('/')}/embeddings",
                headers=headers,
                json=payload,
                timeout=45,
            )
            resp.raise_for_status()
            data = sorted(resp.json()["data"], key=lambda d: d["index"])
            return [d["embedding"] for d in data]
        except Exception as exc:
            last_err = exc
            if attempt < 3:
                time.sleep(attempt * 2)
    raise RuntimeError(f"NRP embedding request failed after 3 attempts: {last_err}") from last_err


def _ensure_collection(client: Any, collection: str, dim: int) -> None:
    if client.has_collection(collection):
        return
    from pymilvus import DataType

    schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
    schema.add_field(field_name="id", datatype=DataType.VARCHAR, is_primary=True, max_length=128)
    schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=dim)
    schema.add_field(field_name="ticker", datatype=DataType.VARCHAR, max_length=16)
    schema.add_field(field_name="kind", datatype=DataType.VARCHAR, max_length=48)
    schema.add_field(field_name="sector", datatype=DataType.VARCHAR, max_length=64)
    schema.add_field(field_name="as_of", datatype=DataType.VARCHAR, max_length=40)
    schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=8192)

    index_params = client.prepare_index_params()
    index_params.add_index(field_name="vector", index_type="AUTOINDEX", metric_type="COSINE")
    client.create_collection(
        collection_name=collection,
        schema=schema,
        index_params=index_params,
    )
    print(f"Created Milvus collection '{collection}' (dim={dim}, metric=COSINE).")


def sync(dry_run: bool = False, limit: int | None = None) -> int:
    records = build_records()
    if limit is not None and limit >= 0:
        records = records[:limit]

    counts = Counter(r["kind"] for r in records)
    print(f"Prepared {len(records)} Buffett dashboard records for Milvus: {dict(counts)}")

    if dry_run:
        for sample in records[:2]:
            print(
                f"  [sample {sample['kind']} | {sample['ticker'] or 'ALL'} | {sample['id']}] "
                f"{sample['text'][:220]}"
            )
        print("Dry run complete; no network calls made.")
        return 0

    user = os.environ.get("MILVUS_USER", "").strip()
    password = os.environ.get("MILVUS_PASSWORD", "").strip()
    api_key = os.environ.get("NRP_API_KEY", "").strip()
    if not (user and password and api_key):
        missing = [
            name
            for name, val in [
                ("MILVUS_USER", user),
                ("MILVUS_PASSWORD", password),
                ("NRP_API_KEY", api_key),
            ]
            if not val
        ]
        print(
            f"NRP Milvus sync skipped (missing secret(s): {', '.join(missing)}); "
            "git CSV storage remains active."
        )
        return 0

    if not records:
        print("No records to sync to Milvus.")
        return 0

    uri = os.environ.get("MILVUS_URI", "").strip() or DEFAULT_MILVUS_URI
    db_name = os.environ.get("MILVUS_DB", "").strip()
    collection = os.environ.get("MILVUS_COLLECTION", "").strip() or DEFAULT_COLLECTION
    base_url = os.environ.get("NRP_BASE_URL", "").strip() or DEFAULT_NRP_BASE

    model = _discover_embed_model(base_url, api_key)
    print(f"Using NRP embedding model: {model}")

    from pymilvus import MilvusClient

    client_kwargs: dict[str, Any] = {"uri": uri, "token": f"{user}:{password}"}
    if db_name:
        client_kwargs["db_name"] = db_name
    client = MilvusClient(**client_kwargs)

    upserted = 0
    ensured = False
    for start in range(0, len(records), BATCH_SIZE):
        batch = records[start : start + BATCH_SIZE]
        vectors = _embed_batch(base_url, api_key, model, [r["text"] for r in batch])
        if not ensured:
            _ensure_collection(client, collection, len(vectors[0]))
            ensured = True
        rows = [{**rec, "vector": vec} for rec, vec in zip(batch, vectors)]
        client.upsert(collection_name=collection, data=rows)
        upserted += len(rows)

    print(
        f"Synced {upserted} records to NRP Milvus collection '{collection}'"
        f"{f' (db={db_name})' if db_name else ''}."
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Buffett dashboard data to NRP-managed Milvus.")
    parser.add_argument("--dry-run", action="store_true", help="Build records locally without connecting.")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of records (for smoke tests).")
    args = parser.parse_args()
    return sync(dry_run=args.dry_run, limit=args.limit)


if __name__ == "__main__":
    sys.exit(main())
