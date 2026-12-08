"""Ctrl+P quick open: fuzzy names, current project first, Enter opens, Escape closes."""
from helpers import create_doc, put_file, register
from playwright.sync_api import expect


def test_quick_open_finds_and_opens_a_file(page):
    register(page, "e2e_quick")
    create_doc(page, "Quick")
    pid = page.evaluate("() => teNav.navPid()")
    assert put_file(page.request, pid, "chapters/methods.typ", "= Methods\n").ok
    assert put_file(page.request, pid, "refs.bib", "@book{a, title={A}}\n").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+p")
    box = page.locator("#quickOpen")
    expect(box).to_be_visible()
    expect(box.locator("input")).to_be_focused()
    page.keyboard.type("mthd")  # a subsequence still matches
    expect(box.locator(".qoRow").first).to_contain_text("methods.typ")
    expect(box.locator(".qoRow").first).to_contain_text("chapters")
    page.keyboard.press("Enter")
    expect(box).to_have_count(0)
    expect(page.locator("#tabs")).to_contain_text("methods.typ")

    page.keyboard.press("ControlOrMeta+p")
    page.keyboard.type("zzzz")
    expect(box.locator(".qoEmpty")).to_be_visible()
    page.keyboard.press("Escape")
    expect(box).to_have_count(0)


def test_quick_open_reaches_other_projects(page):
    register(page, "e2e_quick_other")
    create_doc(page, "Here")
    other = page.request.post("/api/projects", data={"title": "Elsewhere"}).json()["id"]
    assert put_file(page.request, other, "notes.txt", "hi\n").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.keyboard.press("ControlOrMeta+p")
    page.keyboard.type("notes")
    row = page.locator("#quickOpen .qoRow").first
    expect(row).to_contain_text("Elsewhere")
    row.click()
    expect(page.locator("#projName")).to_have_text("Elsewhere")
