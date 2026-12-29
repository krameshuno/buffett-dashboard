"""Berkshire Hathaway's portfolio from its 13F filings: holdings by quarter, every purchase
and sale (with stock splits recognized as splits, not purchases), and each current holding's
history: when it was first held, how long, and when and by how much it was trimmed.
"""

from __future__ import annotations

import re

import numpy as np
import pandas as pd

import config
from pipeline_utils import read_csv_or_none, write_csv_if_changed

SPLITS = [2, 3, 4, 5, 7, 8, 10, 15, 20]
ALIASES = {"GOOG": "GOOGL"}           # other share classes of watchlist companies
COMMON = {"COM", "COMMON", "COMMON STOCK", "COM NEW", "SHS", "ORD", "ORD SHS", "COM STK", "COMMON SHS"}


def quarter(period: str) -> str:
    return str(pd.Period(period, freq="Q"))


def tidy(name: str) -> str:
    """'BANK OF AMERICA CORP /DE/' -> 'Bank of America Corp'; mixed-case names are kept."""
    name = re.sub(r"\s*/[A-Z]{2,3}/?\s*$", "", str(name)).replace(",", "").strip()
    if name != name.upper():
        return name
    small = {"Of", "And", "The", "De", "Del", "For"}
    words = []
    for w in name.split():
        t = w.title() if any(ch in "AEIOU" for ch in w.upper()) or len(w) > 3 else w.upper()   # keep IBM, HP
        words.append(t.lower() if t in small and words else t)
    return " ".join(words)


def share_class(cls: str) -> str:
    """'CAP STK CL A' -> 'Class A', 'COM SER C' -> 'Series C', common stock -> ''."""
    c = str(cls).upper()
    m = re.search(r"\bCL(?:ASS)?\s+([A-Z])\b", c)
    if m:
        return f"Class {m.group(1)}"
    m = re.search(r"\bSER(?:IES)?\s+([A-Z])\b", c)
    return f"Series {m.group(1)}" if m else ""


def display_name(issuer: str, cls: str, preferred: str | None = None) -> str:
    """The dashboard's own name for the company if it has one, else the SEC's, else the filing's."""
    name = preferred or tidy(issuer)
    sc = share_class(cls)
    return f"{name} ({sc})" if sc else name


def apply_amendments(raw: pd.DataFrame) -> pd.DataFrame:
    """One set of holdings per quarter: the original 13F, then amendments in filing order.
    A restatement replaces the quarter; a "new holdings" amendment adds the positions that
    were kept confidential in the original."""
    out = []
    for period, g in raw.groupby("period"):
        held: dict[str, dict] = {}
        for accn, f in g.sort_values(["filed", "accession"]).groupby(["filed", "accession"], sort=False):
            form, kind = f["form"].iloc[0], str(f["amendment_type"].iloc[0] or "").upper()
            rows = {r["cusip"]: r for r in f.to_dict("records")}
            if form == "13F-HR" or "RESTATEMENT" in kind:
                held = rows
            else:                                   # NEW HOLDINGS (or unspecified): add what is new
                for c, r in rows.items():
                    held.setdefault(c, r)
        out += list(held.values())
    return pd.DataFrame(out)


def build_holdings(raw: pd.DataFrame, tickers: pd.DataFrame | None, listing: pd.DataFrame | None = None) -> pd.DataFrame:
    df = apply_amendments(raw)
    df = df[df["shares"] > 0].copy()
    tick = {} if tickers is None else dict(zip(tickers["cusip"], tickers["ticker"].fillna("")))
    sec_names = {} if listing is None else dict(zip(listing["ticker"], listing["name"]))
    latest = df.sort_values("period").groupby("cusip")[["issuer", "title_of_class"]].last()

    def name_for(c):
        t = tick.get(c, "") or ""
        base = t.split("-")[0] if t else ""
        preferred = config.WATCHLIST.get(t) or config.WATCHLIST.get(base) or config.WATCHLIST.get(ALIASES.get(t, "")) or \
            (tidy(sec_names[t]) if t in sec_names else tidy(sec_names[base]) if base in sec_names else None)
        return display_name(latest.loc[c, "issuer"], str(latest.loc[c, "title_of_class"]), preferred)
    df["name"] = df["cusip"].map(name_for)
    df["ticker"] = df["cusip"].map(lambda c: tick.get(c, "") or "")
    df["total"] = df.groupby("period")["value"].transform("sum")
    df["pct"] = 100 * df["value"] / df["total"]
    df["price"] = df["value"] / df["shares"]
    df["quarter"] = df["period"].map(quarter)
    filed = raw.groupby("period")["filed"].max()              # the latest 13F (or amendment) for the quarter
    df["filed"] = df["period"].map(filed)
    return df[["period", "quarter", "cusip", "ticker", "name", "shares", "value", "pct", "price", "filed"]] \
        .sort_values(["period", "value"], ascending=[True, False]).reset_index(drop=True)


def build_changes(h: pd.DataFrame) -> pd.DataFrame:
    """Share-count change for every holding between consecutive quarters."""
    periods = sorted(h["period"].unique())
    names = h.groupby("cusip")[["name", "ticker"]].last()
    wide_sh = h.pivot_table(index="cusip", columns="period", values="shares", aggfunc="sum").reindex(columns=periods)
    wide_px = h.pivot_table(index="cusip", columns="period", values="price", aggfunc="last").reindex(columns=periods)
    rows = []
    for c in wide_sh.index:
        for i in range(1, len(periods)):
            p0, p1 = periods[i - 1], periods[i]
            a, b = wide_sh.loc[c, p0], wide_sh.loc[c, p1]
            a, b = (0.0 if pd.isna(a) else a), (0.0 if pd.isna(b) else b)
            if a == 0 and b == 0:
                continue
            split = 1
            if a > 0 and b > 0:
                ratio = b / a
                px0, px1 = wide_px.loc[c, p0], wide_px.loc[c, p1]
                for r in SPLITS:
                    if abs(ratio / r - 1) < 0.1 and pd.notna(px0) and pd.notna(px1) and abs(px1 * r / px0 - 1) < 0.35:
                        split = r
                        break
            before = a * split
            if before == 0:
                action, chg = "New position", np.nan
            elif b == 0:
                action, chg = "Sold out", -100.0
            else:
                chg = 100 * (b / before - 1)
                action = ("No change" if abs(chg) < config.BERKSHIRE_NO_CHANGE_PCT
                          else "Added" if chg > 0 else "Trimmed")
            px = wide_px.loc[c, p1] if b > 0 else wide_px.loc[c, p0] / split
            rows.append({"period": p1, "quarter": quarter(p1), "cusip": c, "ticker": names.loc[c, "ticker"],
                         "name": names.loc[c, "name"], "shares_before": before, "shares_after": b,
                         "change_pct": chg, "action": action, "split": split,
                         "est_value": (b - before) * px if pd.notna(px) else np.nan})
    return pd.DataFrame(rows).sort_values(["period", "name"]).reset_index(drop=True)


def build_current(h: pd.DataFrame, ch: pd.DataFrame) -> pd.DataFrame:
    """The latest quarter's holdings, each with its history in the filings."""
    periods = sorted(h["period"].unique())
    last = periods[-1]
    cur = h[h["period"] == last].copy()
    first_data = quarter(periods[0])
    out = []
    for r in cur.itertuples():
        held = h[h["cusip"] == r.cusip]["period"].tolist()
        # Start of the current unbroken run of quarters.
        idx = len(periods) - 1
        while idx > 0 and periods[idx - 1] in held:
            idx -= 1
        since = periods[idx]
        run = ch[(ch["cusip"] == r.cusip) & (ch["period"] > since)]
        trims = run[run["action"] == "Trimmed"]
        adds = run[run["action"] == "Added"]
        moves = run[run["action"].isin(["Trimmed", "Added"])]
        this_q = ch[(ch["cusip"] == r.cusip) & (ch["period"] == last)]
        act = this_q["action"].iloc[0] if not this_q.empty else "No change"
        chg = this_q["change_pct"].iloc[0] if not this_q.empty else np.nan
        last_move = moves["period"].max() if not moves.empty else None
        out.append({
            "cusip": r.cusip, "ticker": r.ticker, "name": r.name, "shares": r.shares, "value": r.value, "pct": r.pct,
            "last_quarter_action": act, "last_quarter_change": chg,
            "held_since": f"{first_data} or earlier" if idx == 0 else quarter(since),
            "quarters_held": len(periods) - idx,
            "trims": len(trims), "adds": len(adds),
            "last_trim": quarter(trims["period"].max()) if not trims.empty else "",
            "last_trim_pct": float(trims.sort_values("period")["change_pct"].iloc[-1]) if not trims.empty else np.nan,
            "total_trimmed_pct": (100 * (1 - np.prod(1 + trims["change_pct"] / 100))) if not trims.empty else 0.0,
            "unchanged_since": quarter(last_move) if last_move else (f"{first_data} or earlier" if idx == 0 else quarter(since)),
            "quarters_unchanged": len([p for p in periods if p > (last_move or since)]),
        })
    return pd.DataFrame(out).sort_values("value", ascending=False).reset_index(drop=True)


_SUFFIX = {"inc", "corp", "corporation", "co", "company", "ltd", "plc", "the", "hldgs", "holdings", "holding",
           "group", "new", "nv", "n", "v", "sa", "ag", "spa", "de", "del", "com", "class", "cl", "a", "b", "c"}


def _norm(name: str) -> str:
    words = re.sub(r"\(.*?\)|[^a-z0-9 ]", " ", str(name).lower()).split()
    return " ".join(w for w in words if w not in _SUFFIX)


def _rows_for(ticker: str, name: str | None, h: pd.DataFrame) -> pd.DataFrame:
    """Every holding row (all share classes) for a company, by ticker, else by name."""
    t = ticker.upper().strip()
    base = re.split(r"[-.]", t)[0]
    alias = {t, ALIASES.get(t, t)} | {k for k, v_ in ALIASES.items() if v_ == t}
    tk = h["ticker"].fillna("").astype(str).str.upper()
    hit = h[tk.isin(alias) | (tk.str.split(r"[-.]", regex=True).str[0] == base) & (base != "")]
    if hit.empty and name:
        n = _norm(name)
        if n:
            hit = h[h["name"].map(_norm) == n]
    return hit


def position(ticker: str, name: str | None, h: pd.DataFrame | None, ch: pd.DataFrame | None) -> dict:
    """Berkshire Hathaway's position in one company from its 13F filings: held now (how much, and
    whether it has been trimming or adding lately), held before and sold out, or never held.
    Each share class (Alphabet A and C) is a line of its own; totals add them up."""
    out: dict = {"status": "No data", "lines": [], "classes": []}
    if h is None or h.empty:
        return out
    periods = sorted(h["period"].unique())
    last = periods[-1]
    out.update(quarter=quarter(last), period=last, first_quarter=quarter(periods[0]),
               filed=str(h.loc[h["period"] == last, "filed"].max()) if "filed" in h else "")
    rows = _rows_for(ticker, name, h)
    if rows.empty:
        out["status"] = "Never held"
        return out
    total_now = h.loc[h["period"] == last, "value"].sum()
    now = rows[rows["period"] == last]
    recent_q = periods[-config.BERKSHIRE_RECENT_QUARTERS:]
    moves = ch[ch["cusip"].isin(rows["cusip"].unique())] if ch is not None and not ch.empty else pd.DataFrame(
        columns=["period", "cusip", "action", "change_pct", "shares_before", "shares_after", "est_value", "name"])
    for c, g in rows.groupby("cusip"):
        g = g.sort_values("period")
        m = moves[moves["cusip"] == c].sort_values("period")
        held_now = last in set(g["period"])
        held = set(g["period"])
        idx = len(periods) - 1
        if held_now:
            while idx > 0 and periods[idx - 1] in held:
                idx -= 1
        run = m[m["period"] > periods[idx]] if held_now else m
        cls = {"cusip": c, "name": g["name"].iloc[-1], "held_now": held_now,
               "peak_pct": float(g["pct"].max()), "peak_quarter": quarter(g.loc[g["pct"].idxmax(), "period"]),
               "first_quarter": quarter(g["period"].min()),
               "held_since": (f"{quarter(periods[0])} or earlier" if held_now and idx == 0 else
                              quarter(periods[idx]) if held_now else quarter(g["period"].min())),
               "trims": int((run["action"] == "Trimmed").sum()), "adds": int((run["action"] == "Added").sum()),
               "recent": [{"quarter": quarter(r.period), "action": r.action, "change_pct": r.change_pct,
                           "shares_before": r.shares_before, "shares_after": r.shares_after, "est_value": r.est_value}
                          for r in m[m["period"].isin(recent_q)].itertuples()
                          if r.action != "No change"]}
        if held_now:
            r = g[g["period"] == last].iloc[0]
            cls.update(shares=float(r["shares"]), value=float(r["value"]), pct=float(r["pct"]),
                       rank=int((h.loc[h["period"] == last].groupby("cusip")["value"].sum() > r["value"]).sum()) + 1)
            lastmove = m[m["period"] == last]
            cls["last_action"] = lastmove["action"].iloc[0] if not lastmove.empty else "No change"
            cls["last_change"] = float(lastmove["change_pct"].iloc[0]) if not lastmove.empty else 0.0
            peak_sh = g["shares"].max()
            cls["off_peak_pct"] = 100 * (1 - r["shares"] / peak_sh) if peak_sh > 0 else 0.0
        else:
            lastp = g["period"].max()
            gone = m[(m["action"] == "Sold out")]
            cls.update(last_held=quarter(lastp), shares_last=float(g.loc[g["period"] == lastp, "shares"].iloc[0]),
                       value_last=float(g.loc[g["period"] == lastp, "value"].iloc[0]),
                       sold_quarter=quarter(gone["period"].max()) if not gone.empty else
                       quarter(periods[periods.index(lastp) + 1]) if periods.index(lastp) + 1 < len(periods) else "")
        out["classes"].append(cls)
    out["classes"].sort(key=lambda c_: (not c_["held_now"], -(c_.get("value") or 0)))
    held = [c_ for c_ in out["classes"] if c_["held_now"]]
    if held:
        out["shares"] = sum(c_["shares"] for c_ in held)
        out["value"] = sum(c_["value"] for c_ in held)
        out["pct"] = 100 * out["value"] / total_now if total_now else np.nan
        out["rank"] = min(c_["rank"] for c_ in held)
        acts = [x for c_ in held for x in c_["recent"]]
        trims = [x for x in acts if x["action"] == "Trimmed"]
        adds = [x for x in acts if x["action"] in ("Added", "New position")]
        new = any(x["action"] == "New position" for x in acts)
        if trims and not adds:
            out["status"] = "Held, trimming"
        elif adds and not trims:
            out["status"] = "Held, new position" if new and len(adds) == 1 else "Held, adding"
        elif adds and trims:
            out["status"] = "Held, buying and selling"
        else:
            out["status"] = "Held, unchanged"
        out["recent_trims"], out["recent_adds"] = len(trims), len(adds)
    else:
        out["status"] = "Sold out"
        c0 = max(out["classes"], key=lambda c_: c_.get("sold_quarter") or "")
        out["sold_quarter"] = c0.get("sold_quarter", "")
        out["value_last"] = sum(c_.get("value_last", 0) for c_ in out["classes"])
    return out


def main() -> int:
    raw = read_csv_or_none(config.BERKSHIRE_RAW_FILE, dtype={"cusip": str})
    if raw is None or raw.empty:
        print("No Berkshire 13F data yet.")
        return 0
    tickers = read_csv_or_none(config.CUSIP_TICKERS_FILE, dtype={"cusip": str})
    h = build_holdings(raw, tickers, read_csv_or_none(config.SEC_TICKERS_FILE))
    ch = build_changes(h)
    cur = build_current(h, ch)
    write_csv_if_changed(h, config.BERKSHIRE_HOLDINGS_FILE)
    write_csv_if_changed(ch, config.BERKSHIRE_CHANGES_FILE)
    write_csv_if_changed(cur, config.BERKSHIRE_CURRENT_FILE)
    print(f"Berkshire: {h['quarter'].nunique()} quarters, {len(cur)} holdings in {h['quarter'].iloc[-1]} "
          f"worth ${cur['value'].sum() / 1e9:,.1f}B")
    return 0
