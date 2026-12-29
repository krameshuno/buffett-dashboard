(() => {
const W = new Set(["KO", "AAPL", "AXP", "MCO", "OXY", "CVX", "KHC", "PEP", "PG", "CL", "HSY", "JNJ", "COST", "WMT", "HD", "LOW", "MCD", "NKE", "V", "MA", "MSFT", "GOOGL", "AMZN", "META", "NVDA", "ORCL", "ADBE", "TXN", "UNP", "INTC", "F", "JPM", "BAC", "CB"]);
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
    ft.innerHTML = `<span>Try again in a minute, or open <a href="https://buffett-value-check.streamlit.app/?ticker=${encodeURIComponent(T)}" style="color:#a6c8ff">${esc(T)} in the Streamlit version</a>.</span><button type="button">Close</button>`;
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
  w.postMessage({ ticker: T, worker: "https://buffett-live.sriram882004.workers.dev", base: root + "live/" });
}
window.BuffettLive = { run };
})();
