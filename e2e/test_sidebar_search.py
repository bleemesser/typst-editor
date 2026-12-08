"""Search panel: filter menu, flat results with folder paths, content hits and find handoff."""
from playwright.sync_api import expect

from e2e.helpers import open_entry, put_file, register, show_panel


def _setup(page, name):
    register(page, name)
    created = page.request.post("/api/docs/create", data={
        "title": "Alpha doc", "content": "= Intro\n\nSome needletexte here.\n\n= Other\n\ntail"}).json()
    did = created["id"]
    doc = next(d for d in page.request.get("/api/docs").json()["own"] if d["id"] == did)
    pid = doc["project_id"]
    assert put_file(page.request, pid, "assets/sub/bild1.typ", "#let bananaphone = 1").ok
    assert page.request.post("/api/projects", data={"title": "Beta project"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.wait_for_function("() => teNav.currentProject() !== null")
    show_panel(page, "search")
    return did, pid


def _open_filters(page):
    page.click("#qFilter")
    menu = page.locator("#searchFilters")
    expect(menu).to_be_visible()
    return menu


def _toggle_filter(page, key):
    menu = _open_filters(page)
    menu.locator(f'[data-sf="{key}"]').click()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)


def _has_filter_dot(page):
    return page.locator("#qFilter").evaluate("n => n.classList.contains('has-filters')")


def _result(page, name):
    return page.locator("#searchRes .sres").filter(has=page.locator(".t", has_text=name))


def test_filter_menu_states_and_session_persistence(page):
    _setup(page, "search_filters")
    menu = _open_filters(page)
    for key in ("projects", "shared", "modules", "trash", "content"):
        expect(menu.locator(f'[data-sf="{key}"]')).to_have_attribute("aria-checked", "true")
    expect(menu.locator('[data-sf="outline"]')).to_have_count(0)  # the outline has its own panel
    assert not _has_filter_dot(page)
    menu.locator('[data-sf="trash"]').click()
    expect(menu.locator('[data-sf="trash"]')).to_have_attribute("aria-checked", "false")
    expect(menu.locator('[data-sf="trash"] .ck')).to_have_text("")
    assert _has_filter_dot(page)
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)

    page.reload()
    page.wait_for_function("window.__booted === true")
    show_panel(page, "search")
    menu = _open_filters(page)
    expect(menu.locator('[data-sf="trash"]')).to_have_attribute("aria-checked", "false")
    assert _has_filter_dot(page)
    menu.locator('[data-sf="trash"]').click()
    assert not _has_filter_dot(page)


def test_filter_menu_tools_and_content_checkbox(page):
    register(page, "search_tools")
    show_panel(page, "search")
    page.fill("#q", "anything")
    menu = _open_filters(page)
    expect(menu.locator('[data-sf="content"] .ck')).to_have_text("✓")  # content search is on by default
    menu.locator('[data-sf="content"]').click()
    expect(menu.locator('[data-sf="content"] .ck')).to_have_text("")
    expect(menu.locator('[data-act="clear"]')).to_have_attribute("title", "Clear selection")
    expect(menu.locator('[data-act="reset"]')).to_have_attribute("title", "Reset filters")
    assert _has_filter_dot(page)

    menu.locator('[data-act="reset"]').click()
    expect(menu.locator('[data-sf="content"]')).to_have_attribute("aria-checked", "true")
    assert not _has_filter_dot(page)

    menu.locator('[data-act="clear"]').click()
    expect(menu).to_be_visible()  # stays open so the cleared selection is visible
    for key in ("projects", "modules", "shared", "trash", "content"):
        expect(menu.locator(f'[data-sf="{key}"]')).to_have_attribute("aria-checked", "false")
    expect(page.locator("#q")).to_have_value("anything")  # clear drops the areas, not the query
    expect(page.locator("#searchNone")).to_be_visible()
    expect(page.locator("#searchNone")).to_have_text("No options selected")

    menu.locator('[data-sf="projects"]').click()  # re-checking an area brings the results back
    expect(page.locator("#searchNone")).to_be_hidden()


def test_modules_and_trash_areas_drop_out_when_filtered(page):
    register(page, "search_areas")
    assert page.request.post("/api/templates", data={"name": "needle-module.typ", "content": "#let a = 1"}).ok
    trashed = page.request.post("/api/docs/create", data={"title": "Trash needle", "content": "x"}).json()
    assert page.request.delete(f"/api/docs/{trashed['id']}").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    show_panel(page, "search")

    page.fill("#q", "needle")
    expect(_result(page, "needle-module.typ")).to_be_visible()
    expect(_result(page, "Trash needle")).to_be_visible()
    expect(page.locator("#searchRes .sgrp", has_text="Snippets")).to_be_visible()  # several groups: headed

    _toggle_filter(page, "modules")
    expect(_result(page, "needle-module.typ")).to_have_count(0)
    _toggle_filter(page, "trash")
    expect(_result(page, "Trash needle")).to_have_count(0)
    expect(page.locator("#searchEmpty")).to_be_visible()
    page.click("#qClear")


def test_results_are_flat_rows_with_their_folder(page):
    _setup(page, "search_projects")
    page.fill("#q", "bild1")
    row = _result(page, "bild1.typ")
    expect(row).to_be_visible()
    expect(row.locator(".srSub")).to_have_text("assets/sub")  # the folder in muted text under the name
    expect(page.locator("#searchRes mark.qhit").first).to_have_text("bild1")
    expect(_result(page, "Alpha doc")).to_have_count(0)
    expect(page.locator("#searchRes .sgrp")).to_have_count(0)  # one project: no group headers
    page.keyboard.press("ArrowDown")
    expect(row).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#tabs")).to_contain_text("bild1.typ")
    page.click("#qClear")
    expect(page.locator("#q")).to_have_value("")
    expect(page.locator("#searchRes .sres")).to_have_count(0)


def test_content_search_badges_and_opens_find_in_document(page):
    _setup(page, "search_content")
    page.fill("#q", "needletexte")
    _toggle_filter(page, "content")  # off: only names match
    expect(_result(page, "Alpha doc")).to_have_count(0)
    expect(page.locator("#searchEmpty")).to_be_visible()
    expect(page.locator("#searchEmpty")).to_contain_text("Nothing found")

    _toggle_filter(page, "content")
    row = _result(page, "Alpha doc")
    expect(row).to_be_visible()
    expect(page.locator("#searchEmpty")).to_be_hidden()
    badge = row.locator(".hitN")
    expect(badge).to_have_text("1")
    expect(badge).to_have_attribute("title", "1 content hits – click to open")
    row.click()
    expect(page.locator("#find")).to_be_visible()
    expect(page.locator("#fQ")).to_have_value("needletexte")
    expect(page.locator("#fN")).to_have_text("1/1")

    # Leftover regex / match-case toggles must not change what a search hit finds.
    page.click("#fRe")
    page.click("#fCase")
    page.fill("#q", "needle.exte")  # as a regex this would match; as plain text it must not
    expect(_result(page, "Alpha doc")).to_have_count(0)
    page.fill("#q", "NEEDLETEXTE")
    _result(page, "Alpha doc").click()
    expect(page.locator("#fN")).to_have_text("1/1")
    expect(page.locator("#fRe")).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#fCase")).to_have_attribute("aria-pressed", "false")

    page.fill("#q", "bananaphone")
    module = _result(page, "bild1.typ")
    expect(module.locator(".hitN")).to_have_text("1")
    module.click()
    expect(page.locator("#tabs")).to_contain_text("bild1.typ")
    expect(page.locator("#fQ")).to_have_value("bananaphone")
    expect(page.locator("#cm .cm-find-cur").first).to_be_visible()


def test_outline_panel_ignores_the_search_query(page):
    _setup(page, "search_outline")
    open_entry(page, "Alpha doc")
    page.fill("#q", "other")
    show_panel(page, "ol")
    expect(page.locator("#ol .doc")).to_have_count(2)  # the outline is the document's, not a search area
    show_panel(page, "search")
    expect(page.locator("#q")).to_have_value("other")  # the query waits in its panel


def test_content_search_supports_a_single_character(page):
    _setup(page, "search_one_char")
    created = page.request.post("/api/docs/create", data={"title": "Gamma", "content": "quasar"}).json()
    assert created["id"]
    page.reload()
    page.wait_for_function("window.__booted === true")
    show_panel(page, "search")
    page.fill("#q", "q")
    row = _result(page, "Gamma")
    expect(row).to_be_visible()
    expect(row.locator(".hitN")).to_have_text("1")
    page.click("#qClear")
