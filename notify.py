"""Email alerts for the Buffett dashboard.

The workflow calls this script twice:

    python notify.py snapshot   before collecting: save today's verdicts and prices
    python notify.py alert      after processing: email only if something worth knowing changed

An alert email goes out when a company crosses below (or back above) its buy-below price,
its verdict changes, a new annual report is processed, the market moves to another Buffett
Indicator band, or a collection step fails. Set the repository variable NOTIFY_EVERY_RUN to
"true" to get an email after every run even when nothing changed.

Email settings (repository secrets or variables), the same as the econ dashboard's:
    EMAIL_API_URL, EMAIL_SOURCE    an email web service (one GET request per recipient), or
    SMTP_USERNAME, SMTP_PASSWORD   SMTP login (for example Gmail with an app password)
    EMAIL_TO                       recipients, comma-separated
    EMAIL_SENDER_NAME              sender name (default "Buffett dashboard")
Without them the email is printed and added to the run's summary page instead.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path

import numpy as np
import pandas as pd
import requests

import config

STATE_FILE = Path(os.environ.get("NOTIFY_STATE", "/tmp/buffett_dashboard_before.json"))
SENDER = "Buffett dashboard"


def current_state() -> dict:
    state = {"companies": {}, "market": None, "latest_fy": {}}
    if config.VALUATION_FILE.exists():
        v = pd.read_csv(config.VALUATION_FILE)
        for r in v.itertuples():
            state["companies"][r.ticker] = {
                "name": r.name, "verdict": r.verdict, "price": float(r.price),
                "buy_below": None if pd.isna(r.buy_below) else float(r.buy_below),
                "iv": None if pd.isna(r.iv_base) else float(r.iv_base),
                "grade": r.quality_grade, "passed": int(r.quality_passed), "total": int(r.quality_total),
                "latest_fy": int(r.latest_fy),
                "dam_verdict": getattr(r, "dam_verdict", None) if isinstance(getattr(r, "dam_verdict", None), str) else None,
                "dam_value": None if pd.isna(getattr(r, "dam_value", np.nan)) else float(r.dam_value),
            }
    if config.MARKET_NOW_FILE.exists():
        m = pd.read_csv(config.MARKET_NOW_FILE).iloc[0]
        state["market"] = {"band": m["band"], "pct": float(m["buffett_pct"]), "mos": float(m["margin_of_safety"])}
    if config.BERKSHIRE_HOLDINGS_FILE.exists():
        h = pd.read_csv(config.BERKSHIRE_HOLDINGS_FILE)
        state["berkshire_quarter"] = str(h["quarter"].max()) if not h.empty else None
    return state


def berkshire_summary(quarter: str) -> str:
    """One line on what Berkshire bought and sold in a quarter's 13F."""
    if not config.BERKSHIRE_CHANGES_FILE.exists():
        return f"Berkshire Hathaway filed its 13F for {quarter}."
    ch = pd.read_csv(config.BERKSHIRE_CHANGES_FILE)
    q = ch[ch["quarter"] == quarter]
    cur = pd.read_csv(config.BERKSHIRE_CURRENT_FILE) if config.BERKSHIRE_CURRENT_FILE.exists() else None

    def names(action, with_pct=True):
        rows = q[q["action"] == action].sort_values("change_pct")
        return [f"{r.name} ({r.change_pct:+.0f}%)" if with_pct else r.name for r in rows.itertuples()]
    parts = []
    for label, action, pct in (("new", "New position", False), ("added to", "Added", True),
                               ("trimmed", "Trimmed", True), ("sold out of", "Sold out", False)):
        items = names(action, pct)
        if items:
            parts.append(f"{label} {', '.join(items)}")
    total = f" The stock portfolio was worth ${cur['value'].sum() / 1e9:,.1f}B." if cur is not None and not cur.empty else ""
    what = "; ".join(parts) if parts else "no changes in its holdings"
    return f"Berkshire Hathaway filed its 13F for {quarter}: {what}.{total}"


def describe(before: dict, after: dict) -> list[str]:
    lines = []
    b_c, a_c = before.get("companies", {}), after.get("companies", {})
    for t, a in a_c.items():
        b = b_c.get(t)
        name = f"{a['name']} ({t})"
        if b is None:
            lines.append(f"{name} added to the watchlist: {a['verdict']} ({a['passed']} of {a['total']} tests).")
            continue
        if a["latest_fy"] != b["latest_fy"]:
            lines.append(f"{name} filed its fiscal {a['latest_fy']} annual report: now passes {a['passed']} of "
                         f"{a['total']} tests" + (f", intrinsic value ${a['iv']:,.2f}." if a["iv"] else "."))
        bb, ab = b.get("buy_below"), a.get("buy_below")
        if ab is not None and bb is not None:
            was_below, is_below = b["price"] <= bb, a["price"] <= ab
            if is_below and not was_below:
                lines.append(f"{name} fell below its buy-below price: ${a['price']:,.2f} vs. ${ab:,.2f} "
                             f"(intrinsic value ${a['iv']:,.2f}).")
            elif was_below and not is_below:
                lines.append(f"{name} rose back above its buy-below price: ${a['price']:,.2f} vs. ${ab:,.2f}.")
        if a["verdict"] != b["verdict"]:
            lines.append(f"{name} verdict changed: {b['verdict']} -> {a['verdict']}.")
    bq, aq = before.get("berkshire_quarter"), after.get("berkshire_quarter")
    if aq and bq and aq != bq:
        lines.append(berkshire_summary(aq))
    bm, am = before.get("market"), after.get("market")
    if bm and am and bm["band"] != am["band"]:
        lines.append(f"The market moved from {bm['band'].lower()} to {am['band'].lower()} (Buffett Indicator "
                     f"{am['pct']:.0f}%): the margin of safety is now {am['mos']:.0f}%, which changes every "
                     "buy-below price.")
    return lines


def opportunities(after: dict) -> list[str]:
    """Strong businesses at or below a fair price, cheapest relative to value first."""
    rows = [(t, a) for t, a in after.get("companies", {}).items()
            if a["grade"] == "Strong" and a["iv"] and a["price"] <= a["iv"]]
    rows.sort(key=lambda x: x[1]["price"] / x[1]["iv"])
    return [f"{a['name']} ({t}): ${a['price']:,.2f}, intrinsic value ${a['iv']:,.2f}, buy below "
            f"${a['buy_below']:,.2f}. {a['verdict']}." for t, a in rows]


def _recipients() -> list[str]:
    return [x.strip() for x in os.environ.get("EMAIL_TO", "").split(",") if x.strip()]


def send_email(subject: str, body: str) -> str:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(f"### {subject}\n\n```\n{body}\n```\n\n")
    to = _recipients()
    sender = os.environ.get("EMAIL_SENDER_NAME") or SENDER
    if to and os.environ.get("EMAIL_API_URL") and os.environ.get("EMAIL_SOURCE"):
        for address in to:
            r = requests.get(os.environ["EMAIL_API_URL"], timeout=30, params={
                "name": sender, "email": address, "subject": subject, "body": body,
                "from": sender, "source": os.environ["EMAIL_SOURCE"]})
            if r.status_code >= 400:
                raise RuntimeError(f"Email service returned HTTP {r.status_code} for {address}")
            print(f"Email service accepted the message for {address}.")
        return "sent"
    if to and os.environ.get("SMTP_USERNAME") and os.environ.get("SMTP_PASSWORD"):
        msg = EmailMessage()
        msg["Subject"], msg["To"] = subject, ", ".join(to)
        msg["From"] = f"{sender} <{os.environ['SMTP_USERNAME']}>"
        msg.set_content(body)
        port = int(os.environ.get("SMTP_PORT", "465"))
        server = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
        ctx = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(server, port, context=ctx, timeout=30) as s:
                s.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(server, port, timeout=30) as s:
                s.starttls(context=ctx)
                s.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
                s.send_message(msg)
        print(f"Email sent to {msg['To']}.")
        return "sent"
    print(f"Email not configured; message follows.\n\n{subject}\n\n{body}")
    return "printed"


def is_daily_summary_run(now: datetime | None = None) -> bool:
    """The scheduled run after the 4 p.m. close (GitHub schedule or outside timer) sends the daily summary. Checked by the clock
    in New York, since GitHub can start a scheduled run some minutes late."""
    if os.environ.get("NOTIFY_DAILY_SUMMARY", "").lower() == "false":
        return False
    on_time = (os.environ.get("GITHUB_EVENT_NAME") == "schedule"
               or os.environ.get("RUN_TRIGGER") == "outside-timer")    # cron-job.org
    if not on_time:
        return False
    now = now or datetime.now(ZoneInfo("America/New_York"))
    return now.weekday() < 5 and now.hour >= 16


def closest_to_buy(after: dict, n: int = 5) -> list[str]:
    """Strong businesses nearest their buy-below price."""
    rows = [(t, a) for t, a in after.get("companies", {}).items()
            if a["grade"] == "Strong" and a.get("buy_below") and a["price"] > a["buy_below"]]
    rows.sort(key=lambda x: x[1]["price"] / x[1]["buy_below"])
    return [f"{a['name']} ({t}): ${a['price']:,.2f}, needs to fall {100 * (1 - a['buy_below'] / a['price']):.0f}% "
            f"to ${a['buy_below']:,.2f}" for t, a in rows[:n]]


def build_alert(before: dict, after: dict, failed: list[str]) -> tuple[str, str] | None:
    changes = describe(before, after)
    every = os.environ.get("NOTIFY_EVERY_RUN", "").lower() == "true"
    test = os.environ.get("NOTIFY_TEST", "").lower() == "true"
    daily = is_daily_summary_run()
    if not changes and not failed and not every and not test and not daily:
        return None
    if daily and not failed:
        today = datetime.now(ZoneInfo("America/New_York"))
        subject = (f"Buffett dashboard: daily summary, {today:%b} {today.day}"
                   + (f" ({len(changes)} alert{'s' if len(changes) > 1 else ''})" if changes else ""))
    elif test and not changes and not failed:
        subject = "Buffett dashboard: test email"
    elif failed:
        subject = f"Buffett dashboard: {len(failed)} step{'s' if len(failed) > 1 else ''} failed"
    elif changes:
        subject = f"Buffett dashboard: {len(changes)} alert{'s' if len(changes) > 1 else ''}"
    else:
        subject = "Buffett dashboard: no changes today"
    lines = []
    if test:
        lines += ["This is a test of the Buffett dashboard's email alerts, started by hand from GitHub Actions.",
                  "Real alerts arrive only when something changes: a stock crosses its buy-below price, a verdict",
                  "changes, a new annual report or Berkshire 13F is processed, or the market changes band.", ""]
    if changes:
        lines += ["What changed:"] + [f"  - {c}" for c in changes] + [""]
    if failed:
        lines += [f"Failed steps: {', '.join(failed)}. Earlier data stays on the dashboard.", ""]
    m = after.get("market")
    if m:
        lines.append(f"Market: Buffett Indicator {m['pct']:.0f}% ({m['band'].lower()}); margin of safety {m['mos']:.0f}%.")
    opp = opportunities(after)
    lines += ["", "Strong businesses at or below intrinsic value:"] + ([f"  - {o}" for o in opp] or ["  - None today."])
    if daily or test:
        if not changes:
            lines.insert(0, "No alerts today: no verdict changed and no stock crossed its buy-below price.\n")
        near = closest_to_buy(after)
        if near:
            lines += ["", "Strong businesses closest to their buy-below price:"] + [f"  - {x}" for x in near]
        counts: dict[str, int] = {}
        for a in after.get("companies", {}).values():
            counts[a["verdict"]] = counts.get(a["verdict"], 0) + 1
        dam = [f"{t} ({a['name']}): value ${a['dam_value']:,.2f} vs. price ${a['price']:,.2f}, {a['dam_verdict'].lower()}"
               for t, a in after.get("companies", {}).items()
               if (a.get("dam_verdict") or "").startswith(("Undervalued", "Modestly undervalued")) and a.get("dam_value")]
        lines += ["", "Damodaran-style cash-flow valuation finds these below value:"] + ([f"  - {x}" for x in dam] or ["  - None today."])
        lines += ["", "Watchlist verdicts today:"] + [f"  - {k}: {v}" for k, v in
                                                      sorted(counts.items(), key=lambda kv: -kv[1])]
    lines += ["", f"Dashboard: {config.DASHBOARD_URL}"]
    if os.environ.get("RUN_URL"):
        lines.append(f"Run log: {os.environ['RUN_URL']}")
    lines += ["", "A rule-based reading of Buffett's published criteria, not investment advice."]
    return subject, "\n".join(lines)


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "snapshot":
        STATE_FILE.write_text(json.dumps(current_state()))
        print(f"Saved today's verdicts to {STATE_FILE}")
        return 0
    if cmd == "alert":
        before = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
        failed = [x.strip() for x in os.environ.get("FAILED_STEPS", "").split(",") if x.strip()]
        if not before.get("companies") and os.environ.get("NOTIFY_TEST", "").lower() != "true":
            print("No earlier verdicts to compare with (first run); no alert.")
            return 0
        msg = build_alert(before, current_state(), failed)
        if msg is None:
            print("Nothing worth an email today.")
            return 0
        send_email(*msg)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
