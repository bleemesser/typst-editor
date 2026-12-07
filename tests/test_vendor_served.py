"""1E: self-hosted vendor assets are served; the page needs no external CDN."""
import json
import re
from pathlib import Path
from typing import Any

from backend import deps

ROOT = Path(__file__).resolve().parent.parent
VENDOR_URL = re.compile(r"/vendor/([A-Za-z0-9._-]+)")


def _page_urls() -> list[str]:
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    return sorted(set(VENDOR_URL.findall(html)))


def _manifest(name: str) -> dict[str, Any]:
    return json.loads((ROOT / "vendor" / name).read_text(encoding="utf-8"))


def test_vendor_manifest_matches_disk():
    manifest, engine = _manifest("manifest.json"), _manifest("engine.json")
    assert set(manifest["entry"]) >= {"yjs", "y-websocket", "pdf", "pdf-worker"}
    assert set(engine["entry"]) == {"typst-editor-wasm", "typst-editor-wasm-bg"}
    for m in (manifest, engine):
        assert set(m["files"]) >= set(m["entry"].values())
        for name in m["files"]:
            assert re.search(r"-[0-9a-f]{12,}\.", name), f"no content hash: {name}"
            assert (ROOT / "vendor" / name).is_file(), f"missing: {name}"
    assert set(deps.VENDOR_FILES) == set(manifest["files"]) | set(engine["files"])


def test_vendor_page_urls_served_immutable(c):
    names = _page_urls()
    entries = [*_manifest("manifest.json")["entry"].values(), *_manifest("engine.json")["entry"].values()]
    for name in entries:  # every primary asset is referenced by the page
        assert name in names, name
    for name in names:
        r = c.get(f"/vendor/{name}")
        assert r.status_code == 200, name
        assert r.headers.get("cache-control") == "public, max-age=31536000, immutable", name
    js = c.get("/vendor/" + next(n for n in names if n.startswith("yjs-13")))
    assert js.headers.get("content-type", "").split(";")[0] in {"text/javascript", "application/javascript"}
    wasm_names = [n for n in names if n.endswith(".wasm")]
    assert len(wasm_names) >= 2  # Typst engine plus typstyle
    for name in wasm_names:
        assert "wasm" in c.get(f"/vendor/{name}").headers.get("content-type", ""), name


def test_vendor_unknown_is_404(c):
    assert c.get("/vendor/nope-1234.js").status_code == 404
    assert c.get("/vendor/manifest.json").status_code == 404
    assert c.get("/vendor/engine.json").status_code == 404
    assert c.get("/vendor/../index.html").status_code in (404, 307, 308)


def test_no_cdn_hosts_in_built_page():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    for token in ("esm.sh", "jsdelivr", "cdnjs", "unpkg"):
        assert token not in html, token


def test_csp_self_hosted_only(c):
    csp = c.get("/").headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    for token in ("esm.sh", "jsdelivr", "cdnjs.cloudflare"):
        assert token not in csp, token
