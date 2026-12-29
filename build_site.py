"""Build docs/: a fast, pre-built copy of the Streamlit dashboard, one page per watchlist company.

The page is made by running app.py against a stand-in for Streamlit that records every
heading, caption, metric, table, and D3 chart instead of drawing them, then writing it all
into one HTML file. The charts are the same D3 code as the app, so the two stay in step
without keeping a second copy of the dashboard. Widgets keep their default values (the
date range is the app's default, the last few years).

Run:  python build_site.py      (writes docs/index.html)
"""

from __future__ import annotations

import contextlib
import html
import json
import re
import runpy
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_URL = "https://buffett-value-check.streamlit.app"
CHAT_URL = "https://afise-chat.sriram882004.workers.dev"   # Cloudflare relay that holds the NRP token
LIVE_URL = "https://buffett-live.sriram882004.workers.dev"  # Cloudflare Worker for the live search (worker/)
PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.29.3/full/"
# What live.html needs to run the dashboard in the browser (Pyodide): its Python and its data files.
LIVE_PY = ["app.py", "build_site.py", "config.py", "buffett.py", "graham.py", "berkshire.py", "damodaran.py",
           "d3charts.py", "collect_prices.py", "collect_fundamentals.py", "live.py", "process.py", "sec.py",
           "pipeline_utils.py", "fred.py", "assistant.py", "web_live.py", "chat_widget.js", "chat_widget.css"]
LIVE_DATA = ["metadata.json", "processed/annual.csv", "processed/checks.csv", "processed/valuation.csv",
             "processed/market.csv", "processed/market_now.csv", "processed/berkshire_holdings.csv",
             "processed/berkshire_changes.csv", "processed/berkshire_current.csv", "raw/companies.csv",
             "raw/sec_tickers.csv", "raw/prices_weekly.csv", "raw/damodaran_erp.csv",
             "raw/damodaran_industries.csv", "raw/damodaran_ratings.csv", "raw/damodaran_tickers.csv"]
CHAT_JS = (ROOT / "chat_widget.js").read_text() if (ROOT / "chat_widget.js").exists() else ""
CHAT_CSS = (ROOT / "chat_widget.css").read_text() if (ROOT / "chat_widget.css").exists() else ""
OUT = ROOT / "docs" / "index.html"

try:
    import markdown as _md
except ImportError:          # tiny fallback for **bold**, *italics* and links
    _md = None


def md(text: str) -> str:
    text = str(text)
    if _md:
        return _md.markdown(text)
    t = html.escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"\[(.+?)\]\((.+?)\)", r'<a href="\2">\1</a>', t)
    return f"<p>{t}</p>"


PICK: dict = {}


class _Stop(Exception):
    pass


class Box:
    """One place on the page (the page itself, a tab, a column, an expander)."""

    def __init__(self, kind="box", label=""):
        self.kind, self.label, self.items = kind, label, []

    # context manager: module-level st.* calls go to the innermost open box
    def __enter__(self):
        _stack.append(self)
        return self

    def __exit__(self, *exc):
        _stack.pop()
        return False

    def add(self, piece):
        self.items.append(piece)
        return piece

    # ---- elements ----
    def title(self, t, *a, **k): self.add(f"<h1>{html.escape(str(t))}</h1>")
    def header(self, t, *a, **k): self.add(f"<h2>{html.escape(str(t))}</h2>")
    def subheader(self, t, *a, **k): self.add(f"<h3>{html.escape(str(t))}</h3>")
    def caption(self, t, *a, **k): self.add(f'<div class="cap">{md(t)}</div>')
    def markdown(self, t, *a, **k): self.add(f'<div class="md">{md(t)}</div>')
    write = markdown
    def info(self, t, *a, **k): self.add(f'<div class="info">{md(t)}</div>')
    warning = info
    def divider(self, *a, **k): self.add("<hr>")
    def badge(self, t, color="blue", **k): self.add(f'<span class="badge {color}">{html.escape(str(t))}</span>')

    def metric(self, label, value, delta=None, delta_color="normal", help=None, **k):
        d = ""
        if delta not in (None, ""):
            ds = str(delta)
            cls = "off" if delta_color == "off" else ("neg" if ds.strip().startswith("-") else "pos")
            if delta_color == "inverse":
                cls = {"pos": "neg", "neg": "pos"}.get(cls, cls)
            d = f'<div class="delta {cls}">{html.escape(ds)}</div>'
        tip = f' title="{html.escape(str(help))}"' if help else ""
        self.add(f'<div class="metric"{tip}><div class="ml">{html.escape(str(label))}</div>'
                 f'<div class="mv">{html.escape(str(value))}</div>{d}</div>')

    def dataframe(self, data, *a, **k):
        try:
            if type(data).__name__ == "Styler":
                _n = getattr(Box, "_tid", 0) + 1
                Box._tid = _n
                t = data.set_uuid(f"t{_n}").hide(axis="index").to_html()
            else:
                t = data.to_html(index=False, border=0, na_rep="", float_format=lambda v: f"{v:,.2f}")
        except Exception:
            t = html.escape(str(data))
        self.add(f'<div class="tbl">{t}</div>')
    table = dataframe

    def iframe(self, doc, height=300, **k):
        self.add(f'<iframe loading="lazy" style="height:{int(height)}px" srcdoc="{html.escape(doc, quote=True)}"></iframe>')

    # ---- layout ----
    def columns(self, spec, *a, **k):
        n = spec if isinstance(spec, int) else len(spec)
        cols = [Box("col") for _ in range(n)]
        self.add(("cols", cols))
        return cols

    def tabs(self, labels):
        tabs = [Box("tab", l) for l in labels]
        self.add(("tabs", tabs))
        return tabs

    def expander(self, label, expanded=False, **k):
        b = Box("exp", label)
        self.add(("exp", b))
        return b

    def container(self, border=False, **k):
        b = Box("card" if border else "box")
        self.add(("box", b))
        return b

    def empty(self, *a, **k):
        return self.container()

    # ---- widgets: keep the app's defaults ----
    def slider(self, label, min_value=None, max_value=None, value=None, *a, **k):
        return value if value is not None else min_value

    def selectbox(self, label, options, index=0, *a, **k):
        options = list(options)
        if str(label).startswith("Search any company") and PICK.get("ticker") in options:
            self.add('<div id="company-picker"></div>')
            return PICK["ticker"]
        return options[index] if options and index is not None else None

    def spinner(self, *a, **k):
        return contextlib.nullcontext()

    def radio(self, label, options, index=0, *a, **k): return self.selectbox(label, options, index)
    def multiselect(self, label, options, default=None, *a, **k): return list(default or [])
    def checkbox(self, label, value=False, *a, **k): return value
    def toggle(self, label, value=False, *a, **k): return value
    def download_button(self, *a, **k): return False
    def button(self, *a, **k): return False

    def __getattr__(self, name):          # anything else Streamlit has: ignore quietly
        return lambda *a, **k: None

    # ---- output ----
    def render(self) -> str:
        out = []
        for it in self.items:
            if isinstance(it, str):
                out.append(it)
                continue
            kind, val = it
            if kind == "cols":
                out.append('<div class="cols">' + "".join(f'<div class="col">{c.render()}</div>' for c in val) + "</div>")
            elif kind == "tabs":
                btns = "".join(f'<button class="tb{" on" if i == 0 else ""}" data-i="{i}">{html.escape(t.label)}</button>'
                               for i, t in enumerate(val))
                panes = "".join(f'<section class="pane{" on" if i == 0 else ""}">{t.render()}</section>'
                                for i, t in enumerate(val))
                out.append(f'<nav class="tabs">{btns}</nav>{panes}')
            elif kind == "exp":
                out.append(f'<details><summary>{html.escape(val.label)}</summary>{val.render()}</details>')
            else:
                out.append(f'<div class="{val.kind}">{val.render()}</div>')
        return "".join(out)


_page = Box("page")
_sidebar = Box("sidebar")
_stack: list[Box] = [_page]


def _fake_streamlit() -> types.ModuleType:
    st = types.ModuleType("streamlit")

    def top():
        return _stack[-1]

    for name in ["title", "header", "subheader", "caption", "markdown", "write", "info", "warning",
                 "divider", "badge", "metric", "dataframe", "table", "iframe", "columns", "tabs",
                 "expander", "container", "empty", "slider", "selectbox", "radio", "multiselect",
                 "checkbox", "toggle", "download_button", "button", "spinner"]:
        setattr(st, name, (lambda n: lambda *a, **k: getattr(top(), n)(*a, **k))(name))

    def cache_data(fn=None, **k):
        return fn if fn else (lambda f: f)

    def stop():
        raise _Stop()

    st.cache_data = cache_data
    st.cache_resource = cache_data
    st.stop = stop
    st.set_page_config = lambda *a, **k: None
    st.sidebar = _sidebar
    st.session_state = {}
    st.secrets = {}
    st.query_params = {}
    st.__getattr__ = lambda name: (lambda *a, **k: None)
    comps = types.ModuleType("streamlit.components")
    v1 = types.ModuleType("streamlit.components.v1")
    v1.html = lambda doc, height=300, **k: top().iframe(doc, height)
    comps.v1 = v1
    st.components = comps
    sys.modules["streamlit.components"] = comps
    sys.modules["streamlit.components.v1"] = v1
    return st



# "● Data last checked …" under the title: the last successful data update, read live from GitHub
# Actions. Green within two hours (cron-job.org starts it every hour), gray otherwise.
LIVE_LINE = ('<p class="live" id="live-status" role="status">Prices and data last checked …</p>'
             '<style>.live{margin:-6px 0 10px;color:#A8A8A8;font-size:.85rem}'
             '.live.on::before{content:"●";color:#24a148;margin-right:6px}'
             '.live.off::before{content:"●";color:#6f6f6f;margin-right:6px}</style>'
             """<script>(async function live(){const el=document.getElementById("live-status");if(!el)return;
const ny=d=>new Date(d).toLocaleString("en-US",{timeZone:"America/New_York",month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});
const allowed=()=>{const n=new Date(new Date().toLocaleString("en-US",{timeZone:"America/New_York"}));const d=n.getDay();
return 2;};
try{const r=await fetch("https://api.github.com/repos/krameshuno/buffett-dashboard/actions/workflows/update_data.yml/runs?per_page=1&status=success");
const run=(await r.json()).workflow_runs?.[0];if(!run)throw 0;const ok=(Date.now()-new Date(run.updated_at))<allowed()*3600e3;
const nx=new Date();nx.setSeconds(0,0);if(nx.getMinutes()>=50)nx.setHours(nx.getHours()+1);nx.setMinutes(50);
el.textContent=`Prices and data last checked ${ny(run.updated_at)} · next check about ${nx.toLocaleTimeString("en-US",{timeZone:"America/New_York",hour:"numeric",minute:"2-digit"})} (every hour)`;el.className="live "+(ok?"on":"off");
el.title=ok?"Checked within the last two hours":"No successful check in the last two hours";}
catch(e){el.textContent="Prices and data: checked for new data every hour";el.className="live off";}
setTimeout(live,5*60*1000);})();</script>""")

CSS = """
:root{color-scheme:dark}
body{margin:0;background:#0e1117;color:#e6e6e6;font:15px/1.5 "Source Sans Pro","IBM Plex Sans",system-ui,sans-serif}
main{max-width:1280px;margin:0 auto;padding:24px 28px 60px}
h1{font-size:30px;margin:6px 0 4px}h2{font-size:22px}h3{font-size:19px;margin:26px 0 6px}
a{color:#78a9ff}.cap{color:#a8a8a8;font-size:13.5px}.cap p,.md p,.info p{margin:4px 0}
.info{background:#1c2b44;border-radius:8px;padding:10px 14px;margin:8px 0}
hr{border:0;border-top:1px solid #333;margin:18px 0}
.tabs{display:flex;flex-wrap:wrap;gap:4px;border-bottom:1px solid #333;margin:18px 0 10px;position:sticky;top:0;background:#0e1117;z-index:5}
.tb{background:none;border:0;color:#c6c6c6;font:inherit;padding:10px 14px;cursor:pointer;border-bottom:2px solid transparent}
.tb.on{color:#fff;border-bottom-color:#ff4b4b}.pane{display:none}.pane.on{display:block}
.cols{display:flex;gap:18px;flex-wrap:wrap}.col{flex:1 1 300px;min-width:0}
.metric{padding:8px 2px}.ml{color:#a8a8a8;font-size:14px}.mv{font-size:30px}
.delta{font-size:14px}.delta.pos{color:#24a148}.delta.neg{color:#ff8389}.delta.off{color:#a8a8a8}
.card{border:1px solid #333;border-radius:10px;padding:12px 16px;margin:10px 0}
.badge{display:inline-block;padding:2px 10px;border-radius:12px;font-size:13px;background:#1c2b44;color:#a6c8ff}
.badge.green{background:#0e3b20;color:#6fdc8c}.badge.red{background:#4a1418;color:#ffb3b8}
.badge.orange{background:#4a2a0c;color:#ffb784}.badge.gray{background:#2a2a2a;color:#c6c6c6}
iframe{width:100%;border:0;display:block}
details{border:1px solid #333;border-radius:8px;padding:6px 12px;margin:10px 0}summary{cursor:pointer}
.tbl{overflow:auto;max-height:420px}table{border-collapse:collapse;font-size:13px;width:100%}
th,td{padding:4px 8px;border-bottom:1px solid #262730;text-align:right;white-space:nowrap}
th{position:sticky;top:0;background:#1a1c24}
.side{color:#a8a8a8;font-size:13px;border-top:1px solid #333;margin-top:30px;padding-top:10px}
.side h2,.side h3{font-size:15px;color:#e6e6e6}
"""

JS = """
document.querySelectorAll('nav.tabs').forEach(nav=>{const panes=[];let n=nav.nextElementSibling;
while(n&&n.classList.contains('pane')){panes.push(n);n=n.nextElementSibling}
nav.querySelectorAll('.tb').forEach(b=>b.onclick=()=>{nav.querySelectorAll('.tb').forEach(x=>x.classList.remove('on'));
panes.forEach(p=>p.classList.remove('on'));b.classList.add('on');panes[+b.dataset.i].classList.add('on');
history.replaceState(null,'','#'+encodeURIComponent(b.textContent))})});
const h=decodeURIComponent(location.hash.slice(1));if(h)document.querySelectorAll('.tb').forEach(b=>{if(b.textContent===h)b.click()});
"""


def _run_app() -> str:
    global _page, _sidebar
    _page, _sidebar = Box("page"), Box("sidebar")
    _stack[:] = [_page]
    sys.modules["streamlit"] = _fake_streamlit()
    import os
    os.environ["BUILDING_STATIC_SITE"] = "1"   # app.py skips its live-only chat window
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        with contextlib.suppress(_Stop):
            runpy.run_path(str(ROOT / "app.py"), run_name="__main__")
    finally:
        os.chdir(cwd)
        sys.modules.pop("streamlit", None)
    return _page.render()


def _doc(body: str, ticker: str, tickers: list, names: dict, prefix: str) -> str:
    opts = "".join(f'<option value="{t}"{" selected" if t == ticker else ""}>{html.escape(names.get(t, t))}</option>'
                   for t in tickers)
    picker = (f'<label class="pick">Watchlist <select onchange="location.href=\'{prefix}c/\'+this.value+\'.html\'+location.hash">'
              f'{opts}</select></label> <span class="pick srch">or search any company '
              f'<input id="q" placeholder="Ticker or company name, e.g. UPS" autocomplete="off" spellcheck="false" '
              f'role="combobox" aria-autocomplete="list" aria-controls="qlist" aria-expanded="false">'
              f'<span id="qlist" role="listbox"></span></span>'
              f'<div class="cap">The {len(tickers)} watchlist companies open instantly here. Any other company '
              f"(about 10,000 file with the SEC) is analyzed on this page from its SEC filings, with the same "
              f"tests (about 10 to 30 seconds).</div>"
              + SEARCH_JS.replace("__WATCH__", json.dumps(tickers)).replace("__PREFIX__", prefix))
    body = body.replace('<div id="company-picker"></div>', picker, 1)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>Buffett Stock Dashboard: {html.escape(names.get(ticker, ticker))}</title>"
            f"<style>{CSS}.pick select{{font:inherit;padding:6px 10px;background:#1a1c24;color:#e6e6e6;border:1px solid #444;border-radius:6px;margin-left:8px}}{SEARCH_CSS}</style>"
            f"</head><body><main>{body.replace('</h1>', '</h1>' + LIVE_LINE, 1)}"
            f'<div class="side"><p>Built {stamp} from the dashboard\'s data: SEC EDGAR 10-K filings, daily prices '
            f"and FRED. A rule-based reading of Buffett's published principles for learning, not investment advice.</p></div>"
            f"</main><script>{JS}</script>{_chat(ticker, names, prefix, stamp)}<script src='https://sriramdashboards.web.app/health/badge.js' data-app='buffett' defer></script></body></html>")


def _chat(ticker: str, names: dict, prefix: str, stamp: str) -> str:
    """The floating Ask AI window; questions go to NRP through the Cloudflare relay."""
    if not CHAT_JS:
        return ""
    import assistant
    name = names.get(ticker, ticker).split(" · ", 1)[-1]
    cfg = {"url": CHAT_URL, "system": assistant.SYSTEM, "app": APP_URL, "ticker": ticker,
           "name": name, "prefix": prefix, "built": stamp,
           "title": "Ask AI about the Buffett dashboard",
           "greeting": f"Hi! Ask me anything about **{name}** or any company on the watchlist: Buffett's tests, "
                       "intrinsic value, verdicts or Berkshire Hathaway's holdings.",
           "hints": [f"Is {name} cheap or expensive?", f"Which Buffett tests does {name} fail?",
                     "Which companies pass the most tests?", "Which companies have the most upside?"],
           "label": "Ask AI about the Buffett stock dashboard",
           "sub": "This dashboard's companies only · answers from its data",
           "placeholder": f"Ask about {name} or the watchlist…",
           "nudge": f"<b>👋 Questions about {html.escape(name)}?</b><br>Ask me in plain words, like \"Is it cheap or expensive?\"",
           "foot": "Answers can be wrong and are not investment advice.",
           "ctx_note": f"The dashboard currently shows {ticker} ({name}); questions that name no company are "
                       "about it.\n\n"}
    return (f"<script>const CHAT={json.dumps(cfg)};\n{CHAT_JS}\ninitChat();</script>"
            f"<style>{CHAT_CSS}</style>")


def build() -> Path:
    sys.path.insert(0, str(ROOT))
    import config
    tickers = list(config.WATCHLIST)
    names = {t: f"{t} · {v if isinstance(v, str) else v.get('name', t)}" for t, v in config.WATCHLIST.items()}
    (OUT.parent / "c").mkdir(parents=True, exist_ok=True)
    for t in tickers:
        PICK["ticker"] = t
        body = _run_app()
        (OUT.parent / "c" / f"{t}.html").write_text(_doc(body, t, tickers, names, "../"))
        if t == "KO":
            OUT.write_text(_doc(body, t, tickers, names, ""))
        print(f"  {t}")
    import pandas as pd
    import assistant
    _bc = pd.read_csv(config.BERKSHIRE_CURRENT_FILE) if config.BERKSHIRE_CURRENT_FILE.exists() else None
    _val = pd.read_csv(config.VALUATION_FILE)
    _band = str(_val["market_band"].dropna().iloc[0]) if "market_band" in _val and _val["market_band"].notna().any() else ""
    (OUT.parent / "ctx.txt").write_text(assistant.context(
        _val, pd.read_csv(config.CHECKS_FILE), _bc, market_band=_band)[:110000])
    lst = pd.read_csv(config.SEC_TICKERS_FILE) if config.SEC_TICKERS_FILE.exists() else pd.DataFrame()
    if len(lst):
        tcol = "ticker" if "ticker" in lst else lst.columns[0]
        ncol = "name" if "name" in lst else ("title" if "title" in lst else lst.columns[1])
        rows = lst[[tcol, ncol]].dropna().drop_duplicates(tcol)
        (OUT.parent / "tickers.json").write_text(json.dumps(
            [[str(t), str(n).title() if str(n).isupper() else str(n)] for t, n in rows.itertuples(index=False)]))
    if not OUT.exists():
        OUT.write_text((OUT.parent / "c" / f"{tickers[0]}.html").read_text().replace("../c/", "c/"))
    write_live(tickers)
    (OUT.parent / ".nojekyll").write_text("")
    return OUT


def write_live(tickers: list) -> None:
    """docs/live.html and docs/live/: any company, analyzed in the browser (see web_live.py)."""
    import shutil
    import config
    live = OUT.parent / "live"
    if live.exists():
        shutil.rmtree(live)
    files = []
    for f in LIVE_PY:
        if (ROOT / f).exists():
            (live / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / f, live / f)
            files.append(f)
    for f in LIVE_DATA:
        src = config.DATA_DIR / f
        if src.exists():
            (live / "data" / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, live / "data" / f)
            files.append(f"data/{f}")
    (live / "files.json").write_text(json.dumps(files))
    (live / "runner.js").write_text(RUNNER.replace("__PYODIDE__", PYODIDE))
    (live / "run.js").write_text(RUN_JS.replace("__WATCH__", json.dumps(tickers)).replace("__WORKER__", LIVE_URL)
                                 .replace("__APP__", APP_URL))
    (OUT.parent / "live.html").write_text(LIVE_PAGE.replace("__WATCH__", json.dumps(tickers))
                                          .replace("__WORKER__", LIVE_URL).replace("__CSS__", CSS)
                                          .replace("__APP__", APP_URL))


# Search box: any ticker or company name; the best match (exact ticker first) is picked on Enter.
SEARCH_CSS = """
.srch{position:relative;display:inline-block}
#q{font:inherit;padding:6px 10px;background:#1a1c24;color:#e6e6e6;border:1px solid #444;border-radius:6px;margin-left:8px;width:300px}
#qlist{display:none;position:absolute;left:8px;top:calc(100% + 4px);z-index:50;width:420px;max-width:90vw;background:#1a1c24;
  border:1px solid #444;border-radius:8px;box-shadow:0 8px 24px rgba(0,0,0,.5);overflow:hidden}
#qlist.on{display:block}
#qlist div{padding:7px 12px;cursor:pointer;display:flex;gap:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#qlist div b{min-width:64px;color:#a6c8ff}
#qlist div.on,#qlist div:hover{background:#262f45}
#qlist .w{margin-left:auto;color:#6fdc8c;font-size:12px}
"""

SEARCH_JS = r"""<script>(()=>{
const W = new Set(__WATCH__), P = "__PREFIX__", q = document.getElementById("q"), box = document.getElementById("qlist");
let all = null, hits = [], pick = 0;
const load = () => all || (all = fetch(P + "tickers.json").then(r => r.json()).then(a =>
  a.map(([t, n]) => ({ t, n, T: t.toUpperCase(), N: String(n).toUpperCase(), plain: !/[-.]/.test(t) }))));
// Exact ticker first, then tickers that start with the text, then names whose words start with it,
// then names that contain it; ordinary shares before warrants, units and other classes.
const rank = (x, s) => x.T === s ? 0 : x.T.startsWith(s) ? 1 : (" " + x.N).includes(" " + s) ? 2 : x.N.includes(s) ? 3 : 9;
function find(text) {
  const s = text.split(" · ")[0].trim().toUpperCase();
  if (!s || !Array.isArray(all)) return [];
  const out = [];
  for (const x of all) { const r = rank(x, s); if (r < 9) out.push([r, x.plain ? 0 : 1, W.has(x.t) ? 0 : 1, x.T.length, x]); }
  out.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3]);
  return out.slice(0, 8).map(o => o[4]);
}
const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
function show() {
  box.innerHTML = hits.map((x, i) => `<div role="option" data-i="${i}" class="${i === pick ? "on" : ""}"><b>${esc(x.t)}</b>` +
    `<span>${esc(x.n)}</span>${W.has(x.t) ? '<span class="w">watchlist</span>' : ""}</div>`).join("");
  box.classList.toggle("on", hits.length > 0); q.setAttribute("aria-expanded", hits.length > 0);
}
function go(x) {
  if (!x) return;
  q.value = `${x.t} · ${x.n}`; box.classList.remove("on");
  if (W.has(x.t)) { location.href = P + "c/" + x.t + ".html"; return; }
  q.blur();
  const start = () => window.BuffettLive.run(x.t, x.n, new URL(P || "./", location.href).href);
  if (window.BuffettLive) return start();
  const sc = document.createElement("script"); sc.src = P + "live/run.js"; sc.onload = start;
  sc.onerror = () => { location.href = P + "live.html?t=" + encodeURIComponent(x.t) + "&n=" + encodeURIComponent(x.n); };
  document.head.appendChild(sc);
}
async function update() { await load(); all = await all; hits = find(q.value); pick = 0; show(); }
q.addEventListener("focus", () => { load(); if (q.value) update(); });
q.addEventListener("input", update);
q.addEventListener("keydown", async e => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault(); if (!hits.length) return;
    pick = (pick + (e.key === "ArrowDown" ? 1 : hits.length - 1)) % hits.length; show();
  } else if (e.key === "Enter") {
    e.preventDefault(); await update(); go(hits[pick] || hits[0]);
  } else if (e.key === "Escape") box.classList.remove("on");
});
box.addEventListener("mousedown", e => { const d = e.target.closest("div[data-i]"); if (d) { e.preventDefault(); go(hits[+d.dataset.i]); } });
q.addEventListener("blur", () => setTimeout(() => box.classList.remove("on"), 150));
})()</script>"""


# The progress window and in-place update for a searched company (docs/live/run.js), used by every page.
RUN_JS = r"""(() => {
const W = new Set(__WATCH__);
const STEPS = {
  boot: "Starting the analysis engine in your browser (the first search downloads about 20 MB)",
  code: "Loading the dashboard's code and data",
  running: "Preparing the analysis (the watchlist's market data and Berkshire's 13F history)",
  sec: "Reading its SEC filings (10-K and 10-Q financial statements)",
  prices: "Reading 10 years of daily prices",
  quote: "Getting today's price",
  buffett: "Running Buffett's tests and owner-earnings valuation",
  berkshire: "Checking Berkshire Hathaway's 13F filings",
  graham: "Running Benjamin Graham's tests and formula",
  damodaran: "Running Damodaran's cash-flow valuation",
  page: "Building the page"
};
const CSS = `
#bl-ov{position:fixed;inset:0;background:rgba(5,7,12,.72);z-index:9999;display:flex;align-items:center;justify-content:center;font-family:inherit}
#bl-box{background:#161922;color:#e6e6e6;border:1px solid #333a4d;border-radius:12px;box-shadow:0 18px 50px rgba(0,0,0,.6);
  width:min(560px,92vw);padding:20px 22px 16px}
#bl-box .hd{display:flex;gap:14px;align-items:center;margin-bottom:12px}
#bl-box .sp{width:34px;height:34px;border:4px solid #262a36;border-top-color:#4589ff;border-radius:50%;animation:blsp .9s linear infinite;flex:none}
@keyframes blsp{to{transform:rotate(360deg)}}
#bl-box h2{margin:0;font-size:18px;line-height:1.3}
#bl-box .sub{color:#a8a8a8;font-size:13px;margin-top:2px}
#bl-box .clk{font-variant-numeric:tabular-nums;color:#e6e6e6;font-weight:600}
#bl-box ol{list-style:none;margin:6px 0 10px;padding:0;font-size:14px}
#bl-box li{display:flex;gap:10px;padding:4px 0;color:#c6c6c6}
#bl-box li .m{width:18px;text-align:center;flex:none}
#bl-box li.done .m{color:#4589ff}
#bl-box li.now{color:#fff;font-weight:600}
#bl-box li .s{margin-left:auto;color:#8d8d8d;font-variant-numeric:tabular-nums;font-weight:400}
#bl-box .mini{display:inline-block;width:11px;height:11px;border:2px solid #333a4d;border-top-color:#4589ff;border-radius:50%;animation:blsp .8s linear infinite}
#bl-box .err{background:#4a1418;color:#ffb3b8;border-radius:8px;padding:10px 12px;white-space:pre-wrap;font-size:13px;margin:8px 0}
#bl-box .ft{display:flex;justify-content:space-between;align-items:center;font-size:13px;color:#8d8d8d}
#bl-box button{font:inherit;background:#262a36;color:#e6e6e6;border:1px solid #444;border-radius:6px;padding:5px 12px;cursor:pointer}
`;
const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const mmss = ms => { const s = Math.floor(ms / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const secs = ms => (ms / 1000).toFixed(1) + " s";
let busy = null;

function run(T, N, root, onLivePage) {
  T = String(T).toUpperCase();
  if (W.has(T)) { location.href = root + "c/" + T + ".html"; return; }
  if (busy) busy.cancel();
  if (!document.getElementById("bl-css")) {
    const st = document.createElement("style"); st.id = "bl-css"; st.textContent = CSS; document.head.appendChild(st);
  }
  const label = N ? `${N} (${T})` : T;
  const ov = document.createElement("div"); ov.id = "bl-ov";
  ov.innerHTML = `<div id="bl-box" role="dialog" aria-modal="true" aria-label="Analyzing ${esc(label)}">
    <div class="hd"><div class="sp" aria-hidden="true"></div><div><h2>Analyzing ${esc(label)}</h2>
    <div class="sub">Usually 10 to 30 seconds · elapsed <span class="clk">0:00</span></div></div></div>
    <ol aria-live="polite"></ol>
    <div class="ft"><span>This page updates in place when it is done.</span><button type="button">Cancel</button></div></div>`;
  document.body.appendChild(ov);
  const list = ov.querySelector("ol"), clk = ov.querySelector(".clk"), t0 = Date.now();
  const seen = [];                       // [{key, start}]
  function draw() {
    const now = Date.now();
    list.innerHTML = seen.map((x, i) => {
      const last = i === seen.length - 1, end = last ? now : seen[i + 1].start;
      return `<li class="${last ? "now" : "done"}"><span class="m">${last ? '<span class="mini"></span>' : "✓"}</span>` +
        `<span>${esc(STEPS[x.key] || x.key)}</span><span class="s">${secs(end - x.start)}</span></li>`;
    }).join("");
    clk.textContent = mmss(now - t0);
  }
  const step = k => { if (!seen.some(x => x.key === k)) { seen.push({ key: k, start: Date.now() }); draw(); } };
  const tick = setInterval(draw, 200);
  const w = new Worker(root + "live/runner.js");
  let started = false, over = false;
  const close = () => { over = true; clearInterval(tick); w.terminate(); busy = null; };
  busy = { cancel: () => { close(); ov.remove(); } };
  ov.querySelector("button").onclick = () => { busy.cancel(); if (onLivePage) location.href = root + "index.html"; };
  function fail(text) {
    if (over) return; close();
    ov.querySelector(".sp").style.display = "none";
    ov.querySelector("h2").textContent = "Could not analyze " + label;
    const e = document.createElement("div"); e.className = "err"; e.textContent = text; list.after(e);
    const ft = ov.querySelector(".ft");
    ft.innerHTML = `<span>Try again in a minute, or open <a href="__APP__/?ticker=${encodeURIComponent(T)}" style="color:#a6c8ff">${esc(T)} in the Streamlit version</a>.</span><button type="button">Close</button>`;
    ft.querySelector("button").onclick = () => { ov.remove(); if (onLivePage) location.href = root + "index.html"; };
  }
  w.onmessage = e => {
    const d = e.data || {};
    if (d.step) { started = true; step(d.step); }
    if (d.status) { started = true; step(d.status); }
    if (d.error) fail(d.error);
    if (d.html) {
      step("page"); draw(); close();
      const url = root + "live.html?t=" + encodeURIComponent(T) + (N ? "&n=" + encodeURIComponent(N) : "");
      if (onLivePage) history.replaceState(null, "", url); else history.pushState(null, "", url);
      // The window stays the same, so each inline script gets its own block scope: a second "const CHAT" or
      // "let x" would otherwise be refused as a redeclaration and that script (the Ask AI bubble) would not run.
      const html = d.html.replace(/<script(?![^>]*\bsrc=)([^>]*)>([\s\S]*?)<\/script>/g, (m, a, c) =>
          /type=["']?(?!text\/javascript|module)[a-z]/i.test(a) ? m : `<script${a}>{\n${c}\n}<\/script>`)
        .replace("</body>", "<script>addEventListener('popstate',()=>location.reload())<\/script></body>");
      document.open(); document.write(html); document.close(); window.scrollTo(0, 0);
    }
  };
  w.onerror = e => fail((e && e.message) || "the analysis could not start in this browser");
  setTimeout(() => { if (!started) fail("the analysis did not start within 60 seconds."); }, 60000);
  w.postMessage({ ticker: T, worker: "__WORKER__", base: root + "live/" });
}
window.BuffettLive = { run };
})();
"""


# The Web Worker that runs Python: loads Pyodide and the dashboard's files, then builds the page.
RUNNER = r"""
let py = null;
async function boot(base, say) {
  postMessage({ step: "boot" });
  if (typeof loadPyodide === "undefined") importScripts("__PYODIDE__pyodide.js");
  py = await loadPyodide({ indexURL: "__PYODIDE__" });
  await py.loadPackage(["numpy", "pandas", "requests", "pyodide-http", "micropip"]);
  try { await py.pyimport("micropip").install("markdown"); } catch (e) { /* plain-text fallback */ }
  postMessage({ step: "code" });
  const files = await (await fetch(base + "files.json", { cache: "no-cache" })).json();
  const root = "/home/pyodide/app/";
  await Promise.all(files.map(async f => {
    const r = await fetch(base + f, { cache: "no-cache" });
    if (!r.ok) throw new Error(`Could not load ${f} (${r.status})`);
    const dir = (root + f).split("/").slice(0, -1).join("/");
    py.FS.mkdirTree(dir);
    py.FS.writeFile(root + f, new Uint8Array(await r.arrayBuffer()));
  }));
  py.runPython(["import sys, os", `sys.path.insert(0, "${root}")`, `os.chdir("${root}")`].join("\n"));
}
onmessage = async e => {
  const { ticker, worker, base } = e.data;
  const say = s => postMessage({ status: s });
  try {
    if (!py) await boot(base, say);
    say("running");
    py.globals.set("W", worker); py.globals.set("T", ticker);
    const html = py.runPython(["import web_live", "web_live.setup(W)", "web_live.render(T)"].join("\n"));
    postMessage({ html });
  } catch (err) {
    postMessage({ error: String(err && err.message || err).slice(-1200) });
  }
};
"""

LIVE_PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Buffett Stock Dashboard: analyzing</title>
<style>__CSS__</style></head><body><main><h1>Buffett Stock Dashboard</h1>
<p><a href="index.html">Back to the watchlist</a></p></main>
<script src="live/run.js"></script>
<script>
const Q = new URLSearchParams(location.search);
const T = (Q.get("t") || "").toUpperCase().replace(/[^A-Z0-9.\-]/g, "").slice(0, 12);
if (!T) location.replace("index.html");
else BuffettLive.run(T, (Q.get("n") || "").slice(0, 120), new URL("./", location.href).href, true);
</script></body></html>"""


if __name__ == "__main__":
    p = build()
    print(f"Wrote {p} ({p.stat().st_size / 1024:.0f} KB)")
