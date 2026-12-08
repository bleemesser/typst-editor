"""Preview pipeline: incremental file sync to the worker, error state, zoom, sync gate and read links."""
import json
import re

from playwright.sync_api import expect

from e2e.helpers import put_file, register

PREVIEW_TIMEOUT = 60_000

# records every compile message the page posts to the preview worker
WORK_LOG = """(() => {
  window.__work = []
  const o = Worker.prototype.postMessage
  Worker.prototype.postMessage = function (m, t) {
    if (m && m.cmd === 'work') window.__work.push({ reset: !!m.reset, files: (m.files || []).map(f => f.name), drop: m.drop || [] })
    return o.call(this, m, t)
  }
})()"""


def _open(page, name, content, files=()):
    register(page, name)
    page.request.post("/api/docs/create", data={"title": "Main", "content": content})
    doc = page.request.get("/api/docs").json()["own"][0]
    for path, data in files:
        assert put_file(page.request, doc["project_id"], path, data).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.locator("aside .doc.sub", has_text="Main").first.click()
    page.wait_for_function("window.__docSynced === true")
    expect(page.locator("#preview .pvPage[data-done]").first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    return doc["id"], doc["project_id"]


def _pv_text(page):
    return page.evaluate("() => (window.__pvTexts() || []).map(p => (p || []).map(t => t.s).join(' ')).join(' ')")


def test_file_tab_keystroke_sends_only_that_file(page):
    page.add_init_script(WORK_LOG)
    _open(page, "pipe_tab", '#include "chapter.typ"\n', [
        ("chapter.typ", "Chapter one"), ("big.bin", b"\0" * 2_000_000), ("img.png", b"\x89PNG" + b"\0" * 500_000)])
    page.locator("aside .doc.sub", has_text="chapter.typ").click()
    expect(page.locator("#tabs button.tab", has_text="chapter.typ")).to_have_count(1)
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+End")
    page.evaluate("window.__work = []")
    page.keyboard.type("abc", delay=150)
    page.wait_for_function("() => (window.__pvTexts() || []).some(p => (p || []).some(t => /oneabc/.test(t.s)))", timeout=PREVIEW_TIMEOUT)
    work = page.evaluate("window.__work")
    assert work, "no compile after typing in the file tab"
    for w in work:
        assert not w["reset"], work
        assert w["files"] in ([], ["chapter.typ"]), work


def test_large_text_file_same_length_edit_reaches_preview(page):
    big = "@misc{Alpha, note={" + "x" * 300_000 + "}}\n"
    _open(page, "pipe_big", '#let d = read("big.bib")\n#d.slice(6, 11)\n', [("big.bib", big)])
    page.wait_for_function("() => (window.__pvTexts() || []).some(p => (p || []).some(t => /Alpha/.test(t.s)))", timeout=PREVIEW_TIMEOUT)
    page.locator("aside .doc.sub", has_text="big.bib").click()
    expect(page.locator("#tabs button.tab", has_text="big.bib")).to_have_count(1)
    page.get_by_role("button", name="Source", exact=True).click()
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+Home")
    for _ in range(6):
        page.keyboard.press("ArrowRight")
    for _ in range(5):
        page.keyboard.press("Shift+ArrowRight")
    page.keyboard.type("Bravo")
    page.wait_for_function("() => (window.__pvTexts() || []).some(p => (p || []).some(t => /Bravo/.test(t.s)))", timeout=PREVIEW_TIMEOUT)


def test_error_marks_survive_a_slower_page_count_change(page):
    _open(page, "pipe_err", "#lorem(6000)\n")
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+End")
    page.evaluate("document.execCommand('insertText', false, '#pagebreak()\\nX\\n')")
    page.wait_for_timeout(20)
    page.evaluate("document.execCommand('insertText', false, '#(')")
    page.wait_for_timeout(4_000)
    expect(page.locator("#eBadge")).to_be_visible()
    assert page.locator(".cm-errLine").count() >= 1


def test_compile_error_shows_a_note_over_the_last_pages(page):
    _open(page, "pipe_note", "= Fine\nHello\n")
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.type("#nope")
    note = page.locator("#pvNote")
    expect(note).to_be_visible(timeout=PREVIEW_TIMEOUT)
    expect(note).to_contain_text("last version")
    expect(page.locator("#preview .pvPage[data-done]").first).to_be_visible()
    for _ in range(5):
        page.keyboard.press("Backspace")
    expect(note).to_be_hidden(timeout=PREVIEW_TIMEOUT)


def test_editor_stays_read_only_until_the_first_sync(page):
    register(page, "pipe_gate")
    page.request.post("/api/docs/create", data={"title": "Main", "content": "Server text"})
    held = []

    def hold(ws):
        server = ws.connect_to_server()
        ws.on_message(lambda m: server.send(m))
        server.on_message(lambda m: held.append(m))

    page.route_web_socket(re.compile(r".*/ws.*"), hold)
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.locator("aside .doc.sub", has_text="Main").first.click()
    expect(page.locator("#title")).to_have_text("Main")
    page.wait_for_timeout(500)
    assert not page.evaluate("window.__docSynced")
    expect(page.locator("#cm .cm-content")).to_have_attribute("contenteditable", "false")


def test_zoom_wheel_menu_and_reset(page):
    _open(page, "pipe_zoom", "= Zoom\n" + "#lorem(400)\n")
    zoom = page.locator("#zoomV")
    start = zoom.inner_text()
    box = page.locator("#preview").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 3)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -300)
    page.keyboard.up("Control")
    expect(zoom).not_to_have_text(start)
    assert int(zoom.inner_text().rstrip("%")) > int(start.rstrip("%"))
    zoom.click()
    menu = page.locator("#pvZoomMenu")
    expect(menu).to_be_visible()
    menu.locator("input").fill("150")
    menu.locator("input").press("Enter")
    expect(zoom).to_have_text("150%")
    left = page.locator("#preview").evaluate("el => el.scrollLeft")
    assert left > 0, "zoom kept the left edge instead of the center"
    zoom.click()
    menu.get_by_role("menuitem", name="Reset preview zoom").click()
    expect(page.locator("#fitPageBtn")).to_have_class(re.compile(r"\bon\b"))
    expect(zoom).to_have_text(start)


def test_read_link_compiles_with_project_files(page):
    content = '#let d = read("data/note.txt")\n#d\n#include "chap.typ"\n'
    payload = {"id": "x", "title": "Shared", "content": content, "owner": "alice", "updated_at": "",
               "folder": "", "files": [{"path": "data/note.txt", "version": "1"}, {"path": "chap.typ", "version": "1"}]}
    bodies = {"data/note.txt": "Note from file", "chap.typ": "Chapter from include"}
    page.route("**/api/r/tok123", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(payload)))
    page.route("**/api/r/tok123/files/**", lambda r: r.fulfill(status=200, body=bodies[r.request.url.split("/files/", 1)[1]]))
    page.goto("/?read=tok123")
    expect(page.locator(".readPage").first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    expect(page.locator(".readFallback")).to_have_count(0)


def test_slow_file_list_is_loaded_once_per_switch(page):
    """A file list slower than the render debounce is joined, not restarted by every render."""
    from e2e.helpers import open_entry
    register(page, "pvslow")
    pid = page.request.post("/api/projects", data={"title": "Slow"}).json()["id"]
    for title in ("Main", "Other"):
        assert page.request.post(f"/api/projects/{pid}/docs", data={"title": title, "content": f"= {title}\n#lorem(40)"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 150, "downloadThroughput": -1, "uploadThroughput": -1})
    lists = []
    page.on("request", lambda r: lists.append(r.url) if re.search(r"/api/projects/[^/]+/files$", r.url.split("?")[0]) else None)
    for name in ("Main", "Other", "Main"):
        open_entry(page, name)
        expect(page.locator("#preview .pvPage[data-done]").first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    page.wait_for_timeout(1500)
    assert len(lists) <= 12, f"{len(lists)} file list requests for three opens"
