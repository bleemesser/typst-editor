"""Sidebar shell: rail panels, the project switcher, the rail + menu and the home table."""
import re

from helpers import create_doc, put_file, register, show_panel
from playwright.sync_api import expect


def _project(page, title: str) -> str:
    response = page.request.post("/api/projects", data={"title": title})
    assert response.ok, response.text()
    return response.json()["id"]


def test_rail_tabs_switch_panels_and_fold_the_sidebar(page):
    register(page, "e2e_nav_rail")
    create_doc(page, "Rail doc")
    files = page.locator('.railTabs [data-rail="files"]')
    expect(files).to_have_attribute("aria-selected", "true")
    expect(page.locator("#own .trow", has_text="Rail doc")).to_be_visible()

    page.click('.railTabs [data-rail="trash"]')
    expect(page.locator('.railTabs [data-rail="trash"]')).to_have_attribute("aria-selected", "true")
    expect(page.locator("#trash")).to_be_visible()
    expect(page.locator("#own")).to_be_hidden()

    page.click('.railTabs [data-rail="trash"]')  # the active tab folds the sidebar to the rail
    expect(page.locator("body")).to_have_class(re.compile(r"\bnoside\b"))
    expect(page.locator(".sbRail")).to_be_visible()

    page.click('.railTabs [data-rail="search"]')  # any tab opens its panel again
    expect(page.locator("#q")).to_be_focused()
    expect(page.locator("body")).not_to_have_class(re.compile(r"\bnoside\b"))


def test_rail_plus_opens_its_menu_with_the_sidebar_folded(page):
    register(page, "e2e_nav_plus")
    create_doc(page, "Plus doc")
    page.click("#navToggle")
    expect(page.locator(".sbPanel")).to_be_hidden()
    page.click("#new")
    menu = page.locator("#menu")
    expect(menu).to_be_visible()
    box = menu.bounding_box()
    assert box and box["width"] > 80  # a real menu next to the rail, not one squeezed to the button
    expect(menu.locator("button", has_text="Project")).to_be_visible()
    expect(menu.locator("button", has_text="New file")).to_be_visible()


def test_switcher_finds_and_opens_another_project(page):
    register(page, "e2e_nav_switch")
    create_doc(page, "Alpha")
    pid = _project(page, "Beta library")
    assert put_file(page.request, pid, "logo.png", b"\x89PNG\r\n\x1a\n").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    expect(page.locator("#projName")).to_have_text("Alpha")

    page.click("#projSwitch")
    box = page.locator("#switcher")
    expect(box).to_be_visible()
    expect(box.locator(".swRow")).to_have_count(3)  # Alpha, Beta library, Tutorial
    page.keyboard.type("beta")
    expect(box.locator(".swRow")).to_have_count(1)
    page.keyboard.press("Enter")
    expect(box).to_have_count(0)
    expect(page.locator("#projName")).to_have_text("Beta library")
    expect(page.locator('#own .trow[data-path="logo.png"]')).to_be_visible()
    expect(page.locator("#own .trow", has_text="Alpha")).to_have_count(0)  # one project at a time


def test_home_table_sorts_and_filters_projects(page):
    register(page, "e2e_nav_home")
    for title in ("banana", "Apple", "cherry"):
        _project(page, title)
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.locator('.sbRail [data-rail="home"]').click()
    rows = page.locator("#welcome .wProj .wRowTitle")
    expect(rows.first).to_be_visible()
    page.locator("#welcome .wTh .wc-name").click()
    expect(page.locator("#welcome .wTh .wc-name")).to_have_attribute("aria-sort", "ascending")
    expect(rows).to_have_text(["Apple", "banana", "cherry", "Tutorial"])  # case-insensitive A-Z
    page.locator("#welcome .wTh .wc-name").click()
    expect(rows).to_have_text(["Tutorial", "cherry", "banana", "Apple"])
    page.fill("#welcome .wFind", "an")
    expect(rows).to_have_text(["banana"])
    rows.first.click()
    expect(page.locator("#welcome")).to_be_visible()  # no main document: the project's landing page
    expect(page.locator("#projName")).to_have_text("banana")


def test_tree_keyboard_walks_folds_and_opens(page):
    register(page, "e2e_nav_keys")
    create_doc(page, "Keys")
    pid = page.evaluate("() => teNav.navPid()")
    assert put_file(page.request, pid, "chapters/one.typ", "= One\n").ok
    assert put_file(page.request, pid, "chapters/two.typ", "= Two\n").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    show_panel(page, "files")
    folder = page.locator('#own .trow[data-path="chapters"]')
    expect(folder).to_have_attribute("role", "treeitem")
    folder.focus()
    page.keyboard.press("ArrowLeft")
    expect(page.locator('#own .trow[data-path="chapters"]')).to_have_attribute("aria-expanded", "false")
    expect(page.locator('#own .trow[data-path="chapters/one.typ"]')).to_have_count(0)
    page.keyboard.press("ArrowRight")
    expect(page.locator('#own .trow[data-path="chapters"]')).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("ArrowRight")  # into the first child
    expect(page.locator('#own .trow[data-path="chapters/one.typ"]')).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(page.locator('#own .trow[data-path="chapters/two.typ"]')).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#tabs")).to_contain_text("two.typ")
    expect(page.locator('#own .trow[data-path="chapters/two.typ"]')).to_have_class(re.compile(r"\bcur\b"))
    page.keyboard.press("ArrowLeft")  # a file goes up to its folder
    expect(page.locator('#own .trow[data-path="chapters"]')).to_be_focused()
