"""Uploads that hit an existing name ask Replace, Keep both or Skip, optionally for every remaining file."""
from playwright.sync_api import expect

from e2e.helpers import file_paths, file_text, put_file, register


def _project(page, title="Uploads"):
    api = page.request
    pid = api.post("/api/projects", data={"title": title}).json()["id"]
    for name, data in (("a.txt", "old a"), ("b.txt", "old b"), ("figs/c.txt", "old c")):
        assert put_file(api, pid, name, data).ok
    page.reload()
    page.wait_for_function("window.__booted === true && !!window.fileActions?.project(%r)" % pid)
    return pid


def _upload(page, pid, folder, files):
    page.evaluate("""([pid, folder, files]) => { window.__up = window.fileActions.upload(pid, folder,
      files.map(([name, text]) => new File([text], name, { type: 'text/plain' }))) }""", [pid, folder, files])


def _done(page):
    return page.evaluate("() => window.__up")


def test_keep_both_replace_and_skip(page):
    register(page, "up_conflict")
    pid = _project(page)
    _upload(page, pid, "", [["a.txt", "new a"]])
    expect(page.locator("#mHead")).to_have_text("A file with this name exists")
    expect(page.locator(".upConflict")).to_contain_text("a.txt")
    expect(page.locator("#mNo")).to_have_text("Skip")
    page.click("#mYes")  # Keep both
    assert _done(page) == ["a-2.txt"]
    assert file_text(page.request, pid, "a.txt") == "old a"
    assert file_text(page.request, pid, "a-2.txt") == "new a"
    expect(page.locator("#mNo")).to_have_text("Cancel")  # the shared dialog gets its label back

    _upload(page, pid, "figs", [["c.txt", "new c"]])  # the folder decides where it lands
    page.locator("#mCard .mAlt").click()  # Replace
    assert _done(page) == ["figs/c.txt"]
    assert file_text(page.request, pid, "figs/c.txt") == "new c"

    _upload(page, pid, "", [["b.txt", "new b"]])
    page.click("#mNo")  # Skip
    assert _done(page) == []
    assert file_text(page.request, pid, "b.txt") == "old b"


def test_apply_to_all_asks_once(page):
    register(page, "up_all")
    pid = _project(page)
    _upload(page, pid, "", [["a.txt", "1"], ["b.txt", "2"], ["fresh.txt", "3"]])
    expect(page.locator("#mHead")).to_have_text("A file with this name exists")
    page.locator(".upAll input").check()
    page.click("#mYes")
    assert sorted(_done(page)) == ["a-2.txt", "b-2.txt", "fresh.txt"]
    assert {"a-2.txt", "b-2.txt", "fresh.txt"} <= set(file_paths(page.request, pid))
    expect(page.locator("#modal")).to_be_hidden()


def test_upload_new_version_keeps_the_path(page):
    register(page, "up_version")
    pid = _project(page)
    labels = page.evaluate("([pid]) => window.fileActions.menu(pid, { path: 'a.txt' })", [pid])
    assert "Upload new version…" in labels and "Copy path" in labels and "Download" in labels
    with page.expect_file_chooser() as chooser:
        page.evaluate("""([pid]) => { const items = window.fileMenuList(window.fileActions.project(pid), { path: 'a.txt' })
          items.find(x => x.label === 'Upload new version…').run() }""", [pid])
    chooser.value.set_files(files=[{"name": "other.txt", "mimeType": "text/plain", "buffer": b"version two"}])
    page.wait_for_function("([pid]) => fetch(`/api/projects/${pid}/files/a.txt`).then(r => r.text()).then(t => t === 'version two')", arg=[pid])
    assert "other.txt" not in file_paths(page.request, pid)
