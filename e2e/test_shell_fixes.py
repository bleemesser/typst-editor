"""Shell fixes: indent after calls, completion keys, keyboard escape, dialogs, find, export, review drafts, language."""
from playwright.sync_api import expect

from e2e.helpers import login, put_source, register


def _open_doc(page, name, content="= Intro\n\nSome text here.\n"):
    register(page, name)
    created = page.request.post("/api/docs/create", data={"title": "Alpha doc", "content": content}).json()
    doc = next(d for d in page.request.get("/api/docs").json()["own"] if d["id"] == created["id"])
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.locator("aside .doc.sub", has_text="Alpha doc").first.click()
    expect(page.locator("#title")).to_have_text("Alpha doc")
    expect(page.locator("#wsTxt")).to_contain_text("Live")
    return doc["id"], doc["project_id"]


def _line_texts(page):
    return page.locator("#cm .cm-line").all_inner_texts()


def test_enter_after_closed_call_does_not_indent(page):
    _open_doc(page, "sf_indent")
    put_source(page, "#set text(size: 11pt)")
    page.keyboard.press("ControlOrMeta+End")
    expect(page.locator(".cm-tooltip-autocomplete")).to_have_count(0)  # no argument values after the closing paren
    page.keyboard.press("Enter")
    page.keyboard.type("x")
    expect(page.locator("#cm .cm-line").nth(1)).to_contain_text("x")
    assert page.locator("#cm .cm-line").nth(1).evaluate("n => n.textContent") == "x"  # to_have_text would ignore the indent


def test_enter_accepts_the_selected_completion(page):
    _open_doc(page, "sf_enter")
    put_source(page, "")
    page.keyboard.type("#lore")
    item = page.locator(".cm-tooltip-autocomplete li[aria-selected=true]")
    expect(item).to_contain_text("lorem")
    page.wait_for_timeout(150)  # CodeMirror ignores accept keys in the first moments after the popup opens
    page.keyboard.press("Enter")
    expect(page.locator(".cm-tooltip-autocomplete")).to_have_count(0)
    assert _line_texts(page)[0].startswith("#lorem")
    assert len(_line_texts(page)) == 1  # accepted, no newline


def test_escape_then_tab_leaves_the_editor(page):
    _open_doc(page, "sf_tab")
    page.click("#cm .cm-content")
    page.keyboard.press("Tab")
    assert page.evaluate("() => document.querySelector('#cm').contains(document.activeElement)")
    page.keyboard.press("Escape")
    page.keyboard.press("Tab")
    assert not page.evaluate("() => document.querySelector('#cm').contains(document.activeElement)")


def test_shortcuts_stay_quiet_behind_a_dialog(page):
    _open_doc(page, "sf_modal")
    page.click("#new")
    page.locator("#menu button").first.click()
    expect(page.locator("#modal")).to_be_visible()
    page.keyboard.press("ControlOrMeta+f")
    expect(page.locator("#find")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(page.locator("#modal")).to_be_hidden()


def test_case_insensitive_find_keeps_offsets_after_dotted_capital_i(page):
    _open_doc(page, "sf_find")
    put_source(page, "İstanbul and Ankara")
    page.keyboard.press("ControlOrMeta+f")
    page.fill("#fQ", "ankara")
    expect(page.locator(".cm-find-cur")).to_have_text("Ankara")


def test_export_page_out_of_range_explains_itself(page):
    _open_doc(page, "sf_export")
    expect(page.locator("#preview .pvPage[data-done]").first).to_be_visible(timeout=60_000)
    page.evaluate("() => document.getElementById('dlPdf').click()")
    expect(page.locator("#exportPop")).to_be_visible()
    page.fill("#expPages", "9")
    page.locator("#exportPop .expAct button").click()
    expect(page.locator("#expErr")).to_be_visible()
    expect(page.locator("#exportPop")).to_be_visible()


def test_api_key_dialog_closes_with_escape(page):
    register(page, "sf_keyesc")
    page.click("#railAv")
    pop = page.locator("#setPop")
    expect(pop).to_be_visible()
    pop.locator('.setNavItem[data-category="api"]').click()
    row = pop.locator(".keyCreateRow")
    expect(row).to_be_visible()
    page.wait_for_timeout(600)
    row.locator("input").fill("esc")
    row.locator(".keyCreateBtn").click()
    expect(page.locator("#keySecret")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#keySecret")).to_have_count(0)


def test_versions_offline_shows_a_plain_message(page):
    _open_doc(page, "sf_versions")
    page.context.set_offline(True)
    page.click("#histBtn")
    expect(page.locator("#histPop")).to_contain_text("offline")
    expect(page.locator("#histPop")).not_to_contain_text("Failed to fetch")
    page.context.set_offline(False)


def test_language_switch_relabels_the_role(page):
    _open_doc(page, "sf_lang")
    expect(page.locator("#role")).to_have_text("Owner")
    page.click("#railAv")
    page.locator("#setPop #langSel").select_option("de")
    expect(page.locator("#role")).not_to_have_text("Owner")
    page.locator("#setPop #langSel").select_option("en")
    expect(page.locator("#role")).to_have_text("Owner")


def test_reviewer_typing_offers_suggestions_and_drafts_survive_reload(page):
    assert page.request.post("/api/register", data={"username": "sf_bob", "password": "pass1234pass"}).ok
    _, pid = _open_doc(page, "sf_alice")
    assert page.request.post(f"/api/projects/{pid}/members", data={"username": "sf_bob", "role": "reviewer"}).ok
    page.context.clear_cookies()
    login(page, "sf_bob")
    page.locator("aside .doc.sub", has_text="Alpha doc").first.click()
    expect(page.locator("#wsTxt")).to_contain_text("Live")
    expect(page.locator("#suggestionToggle .toolLbl")).to_be_visible()
    page.click("#cm .cm-content")
    page.keyboard.type("x")
    toast = page.locator("#toast")
    expect(toast).to_contain_text("reviewer")
    toast.locator("button").click()
    expect(page.locator("#sugBar")).to_be_visible()
    page.locator("#cm .cm-line").first.click()
    page.keyboard.press("End")
    page.keyboard.type(" DRAFTED")
    expect(page.locator("#cm .cm-content")).to_contain_text("DRAFTED")
    page.wait_for_timeout(800)  # the draft stash is debounced
    page.reload()
    page.wait_for_function("window.__booted === true")  # the document reopens by itself and offers the draft
    expect(page.locator("#modal")).to_be_visible()
    page.click("#mYes")
    expect(page.locator("#sugBar")).to_be_visible()
    expect(page.locator("#cm .cm-content")).to_contain_text("DRAFTED")


def test_revoke_all_keys_and_password_option(page):
    register(page, "sf_revoke")
    assert page.request.post("/api/keys", data={"name": "one", "role": "editor", "mode": "auto"}).ok
    page.click("#railAv")
    pop = page.locator("#setPop")
    expect(pop.locator("#pwRevokeKeys")).to_have_count(1)
    pop.locator('.setNavItem[data-category="api"]').click()
    expect(pop.locator(".keyRow")).to_have_count(1)
    pop.get_by_role("button", name="Revoke all keys").click()
    page.click("#mYes")
    expect(pop.locator(".keyRow")).to_have_count(0)
    assert page.request.get("/api/keys").json()["keys"] == []
