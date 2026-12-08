"""Ctrl/Shift select several tree entries and act on all of them."""
from helpers import file_paths, put_file, register, tree_row
from playwright.sync_api import expect


def _project(page):
    api = page.request
    pid = api.post("/api/projects", data={"title": "Alpha", "main": True}).json()["id"]
    for name in ("a1.typ", "a2.typ", "a3.typ", "b1.typ"):
        assert put_file(api, pid, name, "= " + name).ok
    assert api.post(f"/api/projects/{pid}/folders", data={"path": "box"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.click("#projSwitch")
    page.keyboard.type("Alpha")
    page.keyboard.press("Enter")
    expect(tree_row(page, "a1.typ")).to_be_visible()
    return pid


def test_ctrl_and_shift_click_select_and_trash_together(page):
    register(page, "e2e_select_trash")
    pid = _project(page)
    tree_row(page, "a1.typ").click()
    tree_row(page, "a3.typ").click(modifiers=["Shift"])
    tree_row(page, "b1.typ").click(modifiers=["ControlOrMeta"])
    tree_row(page, "a2.typ").click(modifiers=["ControlOrMeta"])
    expect(page.locator("aside .sel")).to_have_count(3)
    expect(tree_row(page, "a2.typ")).not_to_have_class("sel")

    tree_row(page, "b1.typ").click(button="right")
    menu = page.locator("#menu")
    expect(menu).to_contain_text("3 selected")
    menu.locator("button.danger").click()
    expect(page.locator("#mHead")).to_contain_text("3 entries")
    page.click("#mYes")
    expect(tree_row(page, "b1.typ")).to_have_count(0)
    assert [p for p in file_paths(page.request, pid) if p.endswith(".typ") and p != "main.typ"] == ["a2.typ"]


def test_shift_arrows_extend_and_a_drag_moves_the_whole_selection(page):
    register(page, "e2e_select_drag")
    pid = _project(page)
    first = tree_row(page, "a1.typ")
    first.focus()
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Shift+ArrowDown")
    expect(page.locator("aside .sel")).to_have_count(3)
    page.keyboard.press("Shift+ArrowUp")
    expect(page.locator("aside .sel")).to_have_count(2)
    page.keyboard.press("ControlOrMeta+Space")
    expect(page.locator("aside .sel")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(page.locator("aside .sel")).to_have_count(0)

    first.click(modifiers=["ControlOrMeta"])
    tree_row(page, "a2.typ").click(modifiers=["ControlOrMeta"])
    expect(page.locator("aside .sel")).to_have_count(2)
    tree_row(page, "a2.typ").drag_to(tree_row(page, "box"))
    expect(tree_row(page, "box/a1.typ")).to_have_count(1)
    expect(tree_row(page, "box/a2.typ")).to_have_count(1)
    assert "a3.typ" in file_paths(page.request, pid)
    assert {"box/a1.typ", "box/a2.typ"} <= set(file_paths(page.request, pid))
