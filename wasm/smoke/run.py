"""Serve the repo, load smoke/index.html in headless Chromium, print the result."""
import functools, http.server, json, sys, threading
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT))
http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
with sync_playwright() as pw:
    b = pw.chromium.launch()
    pg = b.new_page()
    pg.on("pageerror", lambda e: print("pageerror:", e))
    pg.goto(f"http://127.0.0.1:{srv.server_port}/wasm/smoke/index.html")
    pg.wait_for_function("window.__result && window.__result.done", timeout=180000)
    res = pg.evaluate("window.__result")
    b.close()
srv.shutdown()
fails = [k for k, v in res.get("steps", {}).items() if not v["ok"]]
for k, v in res.get("steps", {}).items():
    print(("ok  " if v["ok"] else "FAIL"), k, "" if v["ok"] else json.dumps(v["info"])[:600])
for k in ("firstCompileMs", "bigPages", "bigFirstMs", "incrementalCompileMs", "changedPages", "renderMsAt2x", "metaMs", "pdfMs", "error"):
    if k in res:
        print(k, res[k])
sys.exit(1 if fails or "error" in res else 0)
