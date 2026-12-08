"""Main document: set it from the file menu, open files with no document, and the "No main document" preview."""
from playwright.sync_api import expect

from e2e.helpers import file_text, put_file, register


def _ready(page, pid):
    page.reload()
    page.wait_for_function("window.__booted === true && !!window.fileActions?.project(%r)" % pid)


def test_file_menu_sets_the_main_document(page):
    register(page, "main_menu")
    api = page.request
    pid = api.post("/api/projects", data={"title": "Thesis"}).json()["id"]
    first = api.post(f"/api/projects/{pid}/docs", data={"title": "Draft", "content": "a"}).json()
    api.post(f"/api/projects/{pid}/docs", data={"title": "Final", "content": "b"})
    assert put_file(api, pid, "part.typ", "= Part").ok
    assert api.get(f"/api/projects/{pid}").json()["main_doc"] == first["id"]  # the first document became main
    _ready(page, pid)
    labels = page.evaluate("([pid]) => window.fileActions.menu(pid, { path: 'Final.typ', doc_id: 'x' })", [pid])
    assert "Set as main" in labels and "Stop previewing on its own" in labels
    labels = page.evaluate("([pid]) => window.fileActions.menu(pid, { path: 'part.typ' })", [pid])
    assert "Set as main" in labels and "Preview on its own" in labels
    page.evaluate("([pid]) => window.fileActions.setMain(pid, 'Final.typ')", [pid])
    expect(page.locator("#toast")).to_contain_text("Final.typ is the main document")
    assert api.get(f"/api/projects/{pid}").json()["main_path"] == "Final.typ"


def test_file_without_any_document_opens_and_offers_set_as_main(page):
    register(page, "main_docless")
    api = page.request
    pid = api.post("/api/projects", data={"title": "Loose"}).json()["id"]
    assert put_file(api, pid, "notes.typ", "= Notes\n").ok
    assert put_file(api, pid, "pic.png", b"\x89PNG\r\n\x1a\n").ok
    _ready(page, pid)
    assert page.evaluate("([pid]) => window.fileActions.openFile(pid, 'pic.png')", [pid])
    expect(page.locator("#preview .pvNoMain")).to_contain_text("No main document")
    expect(page.locator("#preview .pvNoMain button")).to_have_count(0)  # an image cannot be main
    assert page.evaluate("([pid]) => window.fileActions.openFile(pid, 'notes.typ')", [pid])
    expect(page.locator("#cm .cm-content")).to_contain_text("= Notes")
    expect(page.locator("#tabs .tab", has_text="notes.typ")).to_be_visible()
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+End")
    page.keyboard.type("More text")
    page.wait_for_function("([pid]) => fetch(`/api/projects/${pid}/files/notes.typ`).then(r => r.text()).then(t => t.includes('More text'))", arg=[pid])
    button = page.locator("#preview .pvNoMain button")
    expect(button).to_have_text("Set as main")
    button.click()
    expect(page.locator("#title")).to_have_text("notes")
    page.wait_for_function("window.__docSynced === true")
    expect(page.locator("#preview .pvPage").first).to_be_visible(timeout=30_000)
    project = api.get(f"/api/projects/{pid}").json()
    assert project["main_path"] == "notes.typ"
    assert "More text" in file_text(api, pid, "notes.typ")
