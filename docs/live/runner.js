
let py = null;
async function boot(base, say) {
  say("Starting Python in your browser (the first visit downloads about 20 MB; later visits are faster)…");
  if (typeof loadPyodide === "undefined") importScripts("https://cdn.jsdelivr.net/pyodide/v0.29.3/full/pyodide.js");
  py = await loadPyodide({ indexURL: "https://cdn.jsdelivr.net/pyodide/v0.29.3/full/" });
  await py.loadPackage(["numpy", "pandas", "requests", "pyodide-http", "micropip"]);
  try { await py.pyimport("micropip").install("markdown"); } catch (e) { /* plain-text fallback */ }
  say("Loading the dashboard's code and data…");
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
    say(`Reading ${ticker}'s SEC filings and prices, then running the Buffett, Graham and Damodaran tests…`);
    py.globals.set("W", worker); py.globals.set("T", ticker);
    const html = py.runPython(["import web_live", "web_live.setup(W)", "web_live.render(T)"].join("\n"));
    postMessage({ html });
  } catch (err) {
    postMessage({ error: String(err && err.message || err).slice(-1200) });
  }
};
