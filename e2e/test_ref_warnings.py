"""Destructive file actions list the texts that still quote what goes; a drop between projects copies first."""
from playwright.sync_api import expect

from e2e.helpers import file_paths, put_file, register

PNG = b"\x89PNG\r\n\x1a\n"


def _setup(page, title="Refs"):
    api = page.request
    pid = api.post("/api/projects", data={"title": title}).json()["id"]
    assert put_file(api, pid, "figs/pic.png", PNG).ok
    assert put_file(api, pid, "loose.png", PNG).ok
    assert api.post(f"/api/projects/{pid}/docs", data={"title": "Main", "content": '#image("figs/pic.png")\n'}).ok
    page.reload()
    page.wait_for_function("window.__booted === true && !!window.fileActions?.project(%r)" % pid)
    return pid


def _trash(page, pid, entries):
    page.evaluate("([pid, entries]) => { window.__t = window.fileActions.trash(pid, entries) }", [pid, entries])


def test_trash_of_a_quoted_file_warns_and_cancel_keeps_it(page):
    register(page, "ref_trash")
    pid = _setup(page)
    _trash(page, pid, [{"kind": "file", "name": "figs/pic.png"}])
    expect(page.locator("#mHead")).to_have_text("This is still in use")
    expect(page.locator(".refWarn .mChange")).to_contain_text("Main.typ")
    expect(page.locator(".refWarn .mChange code")).to_have_text("figs/pic.png")
    page.click("#mNo")
    page.evaluate("() => window.__t")
    assert "figs/pic.png" in file_paths(page.request, pid)
    _trash(page, pid, [{"kind": "file", "name": "figs/pic.png"}])
    page.click("#mYes")
    page.evaluate("() => window.__t")
    assert "figs/pic.png" not in file_paths(page.request, pid)


def test_unquoted_file_goes_without_a_dialog(page):
    register(page, "ref_free")
    pid = _setup(page)
    _trash(page, pid, [{"kind": "file", "name": "loose.png"}])
    page.evaluate("() => window.__t")
    expect(page.locator("#modal")).to_be_hidden()
    assert "loose.png" not in file_paths(page.request, pid)


def test_folder_and_multi_trash_warn(page):
    register(page, "ref_folder")
    pid = _setup(page)
    _trash(page, pid, [{"kind": "folder", "name": "figs"}])
    expect(page.locator(".refWarn")).to_contain_text("figs")
    page.click("#mNo")
    page.evaluate("() => window.__t")
    _trash(page, pid, [{"kind": "file", "name": "figs/pic.png"}, {"kind": "file", "name": "loose.png"}])
    expect(page.locator(".refWarn")).to_contain_text("2 selected")
    page.click("#mYes")
    page.evaluate("() => window.__t")
    left = file_paths(page.request, pid)
    assert "figs/pic.png" not in left and "loose.png" not in left


def test_drop_between_projects_copies_and_move_shows_broken_refs(page):
    register(page, "ref_cross")
    source = _setup(page, "Source")
    target = page.request.post("/api/projects", data={"title": "Target"}).json()["id"]
    page.reload()
    page.wait_for_function("window.__booted === true && !!window.fileActions?.project(%r)" % target)
    drop = "([a, b]) => { window.__d = window.fileActions.copyDrop(a, [{ kind: 'file', name: 'figs/pic.png' }], b) }"
    page.evaluate(drop, [source, target])
    expect(page.locator("#mHead")).to_have_text("Copy to Target?")
    page.click("#mYes")
    page.evaluate("() => window.__d")
    assert "figs/pic.png" in file_paths(page.request, target)
    assert "figs/pic.png" in file_paths(page.request, source)  # a copy never breaks the source

    third = page.request.post("/api/projects", data={"title": "Third"}).json()["id"]
    page.reload()
    page.wait_for_function("window.__booted === true && !!window.fileActions?.project(%r)" % third)
    page.evaluate(drop, [source, third])
    page.locator("#mCard .mAlt").click()  # Move instead
    expect(page.locator("#mHead")).to_have_text("References will break")
    expect(page.locator(".refWarn .mChange")).to_contain_text("Main.typ")
    page.click("#mNo")
    page.evaluate("() => window.__d")
    assert "figs/pic.png" in file_paths(page.request, source)
    assert "figs/pic.png" not in file_paths(page.request, third)
