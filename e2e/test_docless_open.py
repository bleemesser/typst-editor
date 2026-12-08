"""A project with no main document opens without creating anything, and a .typ file can become the main one."""
import re

from helpers import put_file, register
from playwright.sync_api import expect


def _docless(page, name: str) -> str:
    register(page, name)
    pid = page.request.post("/api/projects", data={"title": "Assets only"}).json()["id"]
    assert put_file(page.request, pid, "logo.png", b"\x89PNG\r\n\x1a\n").ok
    assert put_file(page.request, pid, "paper.typ", "= Paper\n").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.click("#projSwitch")
    page.keyboard.type("Assets")
    page.keyboard.press("Enter")
    expect(page.locator("#welcome")).to_contain_text("No main document")
    return pid


def test_docless_project_opens_files_without_creating_a_document(page):
    pid = _docless(page, "e2e_docless")
    page.locator('#own .trow[data-path="logo.png"]').click()
    expect(page.locator("#modal")).to_be_hidden()  # opening a file never asks to create a document
    expect(page.locator('#own .trow[data-path="logo.png"]')).to_have_class(re.compile(r"\bcur\b"))
    assert page.request.get(f"/api/projects/{pid}").json()["main_doc"] == ""
    assert not any(e.get("doc_id") for e in page.request.get(f"/api/projects/{pid}").json()["entries"])


def test_docless_project_sets_a_typ_file_as_main(page):
    _docless(page, "e2e_docless_main")
    page.locator("#welcome .wLine", has_text="paper.typ").locator("button", has_text="Set as main").click()
    expect(page.locator("#title")).to_have_text("paper")
    expect(page.locator('#own .trow[data-path="paper.typ"] .tbMain')).to_be_visible()


def test_switcher_enter_before_the_project_list_loads_opens_the_match(page):
    register(page, "e2e_docless_slow")
    pid = page.request.post("/api/projects", data={"title": "Slow list"}).json()["id"]
    assert put_file(page.request, pid, "logo.png", b"\x89PNG\r\n\x1a\n").ok

    def slow(route):
        page.wait_for_timeout(1500)
        route.continue_()

    page.route(re.compile(r"/api/projects$"), slow)
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.click("#projSwitch")
    page.keyboard.type("Slow")
    page.keyboard.press("Enter")
    expect(page.locator("#welcome")).to_contain_text("No main document")
    expect(page.locator("#welcome .wTitle")).to_have_text("Slow list")
