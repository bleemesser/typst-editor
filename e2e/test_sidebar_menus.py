"""Sidebar row actions open as anchored dropdowns and rename inline."""
import io
import zipfile

from helpers import (
    create_doc,
    docs_in,
    file_paths,
    file_text,
    files_in,
    open_entry,
    put_file,
    register,
    show_panel,
    tree_row,
)
from playwright.sync_api import expect


def _assert_anchored(page, menu, button):
    button_box = menu_box = None
    for _ in range(50):  # a sidebar refresh can replace the anchor row between measurements
        button_box = button.bounding_box()
        menu_box = menu.bounding_box()
        if button_box and menu_box:
            break
        page.wait_for_timeout(20)
    assert button_box and menu_box
    assert menu_box["y"] >= button_box["y"] + button_box["height"] - 1
    # opens rightward from the three-dot instead of stretching to the sidebar's left edge
    assert menu_box["x"] >= button_box["x"] - 1
    assert menu_box["x"] + menu_box["width"] > button_box["x"] + button_box["width"]


def _pid(page):
    return page.evaluate("() => teNav.navPid()")


def _refresh(page, name):
    """Change the open project from outside so the tree repaints under the pointer."""
    assert put_file(page.request, _pid(page), name, "x").ok
    expect(tree_row(page, name)).to_be_visible()


def test_sidebar_doc_menu_anchors_and_renames_inline(page):
    register(page, "e2e_sidebar_doc")
    create_doc(page, "Sidebar menu doc")
    row = page.locator("#own .doc").filter(has=page.locator(".t", has_text="Sidebar menu doc")).first
    row.hover()
    more = row.locator("button[data-side-menu]")
    expect(more).to_be_visible()
    more.click()

    menu = page.locator("#menu")
    expect(menu).to_be_visible()
    expect(page.locator("#modal")).to_be_hidden()
    expect(menu).to_contain_text("Rename")
    expect(menu.locator("button.danger")).to_contain_text("Move to trash")
    _assert_anchored(page, menu, more)

    menu.locator("button").filter(has_text="Rename").click()
    inp = page.locator("#own input.renameInput")
    expect(inp).to_be_visible()
    inp.fill("Sidebar renamed doc")
    inp.press("Enter")
    expect(page.locator("#own .doc .t", has_text="Sidebar renamed doc")).to_be_visible()
    expect(page.locator("#own input.renameInput")).to_have_count(0)


def test_personal_resource_rename_after_sidebar_refresh(page):
    register(page, "e2e_sidebar_personal")
    response = page.request.post("/api/templates", data={"name": "module.typ", "content": "= Module"})
    assert response.ok, response.text()
    page.reload()
    page.wait_for_function("window.__booted === true")
    show_panel(page, "tpl")
    row = page.locator("#tpls .doc").filter(has=page.locator(".t", has_text="module.typ")).first
    expect(row).to_be_visible()
    old_row = row.element_handle()
    row.hover()
    row.locator("button[data-side-menu]").click()
    menu = page.locator("#menu")
    expect(menu).to_be_visible()

    assert page.request.post("/api/templates", data={"name": "trigger.typ", "content": ""}).ok
    expect(page.locator("#tpls .doc .t", has_text="trigger.typ")).to_be_visible()
    assert page.evaluate("node => !node.isConnected", old_row)

    menu.locator("button").filter(has_text="Rename").click()
    inp = page.locator("#tpls input.renameInput")
    expect(inp).to_be_visible()
    assert inp.evaluate("el => [el.selectionStart, el.selectionEnd]") == [0, len("module")]  # extension stays out of the selection
    inp.fill("module-renamed.typ")
    inp.press("Enter")
    expect(page.locator("#tpls .doc .t", has_text="module-renamed.typ")).to_be_visible()


def test_inline_rename_survives_sidebar_refresh(page):
    register(page, "e2e_rename_refresh")
    create_doc(page, "Rename stays")
    row = tree_row(page, "Rename stays.typ")
    row.hover()
    row.locator("button[data-side-menu]").click()
    page.locator("#menu button").filter(has_text="Rename").click()

    inp = page.locator("#own input.renameInput")
    expect(inp).to_be_visible()
    inp.fill("Rename kept")
    assert put_file(page.request, _pid(page), "during.typ", "x").ok
    page.wait_for_function("window.__sidebarDeferred === true")
    expect(inp).to_be_visible()
    inp.press("Enter")
    expect(tree_row(page, "Rename kept.typ")).to_be_visible()
    expect(tree_row(page, "during.typ")).to_be_visible()


def test_sidebar_menu_keyboard_escape_returns_focus(page):
    register(page, "e2e_sidebar_keys")
    create_doc(page, "Keyboard row")
    row = tree_row(page, "Keyboard row.typ")
    row.hover()
    more = row.locator("button[data-side-menu]")
    more.focus()
    more.press("ArrowDown")
    menu = page.locator("#menu")
    expect(menu).to_be_visible()
    expect(menu.locator("button").first).to_be_focused()
    _refresh(page, "keyboard-refresh.typ")  # repaints the tree under the open menu
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(more).to_be_focused()


def test_sidebar_project_menu_opens_anchored(page):
    register(page, "e2e_sidebar_project")
    create_doc(page, "Sidebar project")
    more = page.locator("#projMenu")
    more.click()
    menu = page.locator("#menu")
    expect(menu).to_be_visible()
    expect(menu).to_contain_text("Rename")
    expect(menu.locator("button.danger")).to_contain_text("Move to trash")
    _assert_anchored(page, menu, more)

    menu.locator("button").filter(has_text="Rename").click()
    expect(page.locator("#mInp")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#modal")).to_be_hidden()
    expect(page.locator("#projName")).to_have_text("Sidebar project")


def test_tree_space_and_folder_menus_offer_the_same_create_actions(page):
    register(page, "e2e_plus_menus")
    create_doc(page, "Plus menu doc")
    menu = page.locator("#menu")
    entries = ("New file", "New folder", "Upload files", "Import from my modules")
    group = page.locator("#own .project-group")
    box = group.bounding_box()
    group.click(button="right", position={"x": box["width"] / 2, "y": box["height"] - 6})  # empty space under the rows
    expect(menu).to_be_visible()
    expect(page.locator("#modal")).to_be_hidden()
    for label in entries:
        expect(menu.locator("button").filter(has_text=label)).to_have_count(1)
    menu.locator("button").filter(has_text="New folder").click()
    page.locator("aside input.renameInput").fill("ordner")
    page.keyboard.press("Enter")
    folder = tree_row(page, "ordner")
    folder.hover()
    folder.locator("button[data-side-menu]").click()
    expect(menu).to_be_visible()
    for label in entries[:3]:
        expect(menu.locator("button").filter(has_text=label)).to_have_count(1)
    page.keyboard.press("Escape")


def test_move_submenu_can_be_reached_with_the_mouse(page):
    register(page, "e2e_submenu_reach")
    create_doc(page, "Submenu doc")
    assert page.request.post(f"/api/projects/{_pid(page)}/folders", data={"path": "ziel"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    row = tree_row(page, "Submenu doc.typ")
    row.hover()
    row.locator("button[data-side-menu]").click()
    move = page.locator("#menu button").filter(has_text="Move to").first
    move.hover()
    sub = page.locator("#submenu")
    expect(sub).to_be_visible()
    expect(sub.locator("button").first).to_contain_text("/ziel")

    box = move.bounding_box()
    assert box
    page.mouse.move(box["x"] + box["width"] - 10, box["y"] + box["height"] / 2)
    page.wait_for_timeout(150)
    page.mouse.move(box["x"] + box["width"] + 24, box["y"] + box["height"] / 2 + 12, steps=6)
    page.wait_for_timeout(450)  # longer than the old instant-close window
    expect(sub).to_be_visible()
    page.keyboard.press("Escape")


def test_folder_new_file_lands_in_that_folder(page):
    register(page, "e2e_folder_module")
    create_doc(page, "Folder module")
    pid = _pid(page)
    assert page.request.post(f"/api/projects/{pid}/folders", data={"path": "sub"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    folder = tree_row(page, "sub")
    folder.hover()
    folder.locator("button[data-side-menu]").click()
    page.locator("#menu button").filter(has_text="New file").first.click()
    inp = page.locator("aside input.renameInput")
    expect(inp).to_be_visible()
    page.wait_for_timeout(50)
    value = inp.input_value()
    assert inp.evaluate("el => [el.selectionStart, el.selectionEnd]") == [0, value.rindex(".")]  # only the stem is selected
    inp.fill("mod")
    inp.press("Enter")
    expect(page.locator("#modal")).to_be_hidden()
    expect(page.locator("#tabs button.tab", has_text="mod.typ")).to_be_visible()
    assert "sub/mod.typ" in file_paths(page.request, pid)


def test_module_suggestion_selects_only_the_name(page):
    register(page, "e2e_mod_suggest")
    show_panel(page, "tpl")
    page.click("#tplAdd")
    page.locator("#menu button").filter(has_text="Typst").first.click()
    inp = page.locator("#tpls input.renameInput")
    expect(inp).to_have_value("file.typ")
    page.wait_for_timeout(50)
    assert inp.evaluate("el => [el.selectionStart, el.selectionEnd]") == [0, 4]
    inp.fill("quick")
    inp.press("Enter")
    expect(page.locator("#tpls .doc .t", has_text="quick.typ")).to_be_visible()


def test_rename_keeps_the_folder_path_out_of_the_input(page):
    register(page, "e2e_rename_path")
    create_doc(page, "Rename path")
    pid = next(d["project_id"] for d in page.request.get("/api/docs").json()["own"] if d["title"] == "Rename path")
    assert put_file(page.request, pid, "sub/notes.typ", "= Notes").ok
    page.reload()
    page.wait_for_function("window.__booted === true")

    row = page.locator("aside .doc").filter(has=page.locator(".t", has_text="notes.typ")).first
    row.hover()
    row.locator("button[data-side-menu]").click()
    page.locator("#menu button").filter(has_text="Rename").click()
    inp = page.locator("aside input.renameInput")
    expect(inp).to_have_value("notes.typ")  # no "sub/" prefix
    page.wait_for_timeout(50)
    assert inp.evaluate("el => [el.selectionStart, el.selectionEnd]") == [0, 5]
    inp.fill("renamed.typ")
    inp.press("Enter")
    expect(page.locator("#modal")).to_be_hidden()  # nothing quotes it: no confirmation
    expect(page.locator("aside .doc .t", has_text="renamed.typ")).to_be_visible()
    names = file_paths(page.request, pid)
    assert "sub/renamed.typ" in names and "sub/notes.typ" not in names


def test_duplicate_document_does_not_clone_files_in_other_folders(page):
    register(page, "e2e_duplicate_files")
    create_doc(page, "Duplicate files")
    doc = next(d for d in page.request.get("/api/docs").json()["own"] if d["title"] == "Duplicate files")
    pid = doc["project_id"]
    uploaded = put_file(page.request, pid, "bilder/pfeil.svg", b"<svg/>")
    assert uploaded.ok, uploaded.text()

    page.reload()
    page.wait_for_function("window.__booted === true")
    row = page.locator("#own .doc").filter(has=page.locator(".t", has_text="Duplicate files")).first
    row.hover()
    row.locator("button[data-side-menu]").click()
    page.locator("#menu button").filter(has_text="Duplicate").click()
    expect(page.locator("#own .doc .t", has_text="Duplicate files (copy)")).to_be_visible()

    project = page.request.get(f"/api/projects/{pid}").json()
    assert [f["path"] for f in files_in(project)] == ["bilder/pfeil.svg"]  # the project file stays shared, not cloned
    assert any(d["title"] == "Duplicate files (copy)" for d in docs_in(project))


def test_folder_upload_lands_in_that_folder(page):
    register(page, "e2e_folder_upload")
    create_doc(page, "Folder upload")
    pid = next(d["project_id"] for d in page.request.get("/api/docs").json()["own"] if d["title"] == "Folder upload")
    assert page.request.post(f"/api/projects/{pid}/folders", data={"path": "sub"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")

    for name, mime, data in (("note.txt", "text/plain", b"hello"), ("pic.png", "image/png", b"\x89PNG\r\n")):
        folder = page.locator("aside .fhd.folder").filter(has=page.locator("b", has_text="sub")).first
        folder.hover()
        folder.locator("button.mini").first.click()
        with page.expect_file_chooser() as chooser:
            page.locator("#menu button").filter(has_text="Upload file").first.click()
        chooser.value.set_files({"name": name, "mimeType": mime, "buffer": data})
        expect(page.locator("aside .doc .t", has_text=name)).to_be_visible()

    project = page.request.get(f"/api/projects/{pid}").json()
    assert {"sub/note.txt", "sub/pic.png"} <= {f["path"] for f in files_in(project)}

    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w") as z:
        z.writestr("main.typ", "= Imported")
    folder = page.locator("aside .fhd.folder").filter(has=page.locator("b", has_text="sub")).first
    folder.hover()
    folder.locator("button.mini").first.click()
    with page.expect_file_chooser() as chooser:
        page.locator("#menu button").filter(has_text="Upload file").first.click()
    chooser.value.set_files({"name": "bundle.zip", "mimeType": "application/zip", "buffer": bundle.getvalue()})
    expect(page.locator("#mHead")).to_have_text("Import bundle.zip into Folder upload")
    expect(page.locator("#mCard .mCheck input")).to_be_checked()
    page.click("#mYes")
    expect(page.locator("aside .doc .t", has_text="main")).to_be_visible()
    project = page.request.get(f"/api/projects/{pid}").json()
    assert any(d["title"] == "main" and d["folder"] == "sub" for d in docs_in(project))  # ZIP import lands in the folder


def test_empty_trash_lives_behind_the_panel_three_dot(page):
    register(page, "e2e_trash_menu")
    create_doc(page, "Trash menu doc")
    doc = next(d for d in page.request.get("/api/docs").json()["own"] if d["title"] == "Trash menu doc")
    assert page.request.delete(f"/api/docs/{doc['id']}").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    show_panel(page, "trash")
    more = page.locator(".paneHead .trashMore")
    expect(more).to_be_visible()
    more.click()
    menu = page.locator("#menu")
    expect(menu).to_be_visible()
    expect(menu.locator("button")).to_have_count(1)
    expect(menu.locator("button.danger")).to_have_text("Empty trash")
    menu.locator("button").click()
    expect(page.locator("#mHead")).to_have_text("1 document delete permanently?")
    page.click("#mYes")
    expect(page.locator("#trash")).to_contain_text("Trash is empty")
    expect(page.locator(".paneHead .trashMore")).to_have_count(0)


def test_module_and_trash_rows_sit_close_to_their_sections(page):
    register(page, "e2e_section_indent")
    assert page.request.post("/api/templates", data={"name": "indent.typ", "content": "= Indent"}).ok
    create_doc(page, "Indent trash")
    doc = next(d for d in page.request.get("/api/docs").json()["own"] if d["title"] == "Indent trash")
    assert page.request.delete(f"/api/docs/{doc['id']}").ok
    page.reload()
    page.wait_for_function("window.__booted === true")

    assert page.locator("#tpls .doc").first.evaluate("el => getComputedStyle(el).marginLeft") == "20px"
    assert page.locator("#trash .doc").first.evaluate("el => getComputedStyle(el).marginLeft") == "20px"


def test_move_into_a_subfolder_and_copy_to_another_project(page):
    register(page, "e2e_cross_transfer")
    create_doc(page, "Transfer source")
    pid = _pid(page)
    assert page.request.post(f"/api/projects/{pid}/folders", data={"path": "ziel"}).ok
    target_pid = page.request.post("/api/projects", data={"title": "Transfer target"}).json()["id"]
    page.reload()
    page.wait_for_function("window.__booted === true")

    def menu_for(path):
        row = tree_row(page, path)
        row.hover()
        row.locator("button[data-side-menu]").click()
        return page.locator("#menu")

    menu_for("Transfer source.typ").locator("button").filter(has_text="Move to").first.hover()
    page.locator("#submenu button").filter(has_text="/ziel").click()
    expect(tree_row(page, "ziel/Transfer source.typ")).to_have_count(1)
    paths = [e["path"] for e in page.request.get(f"/api/projects/{pid}").json()["entries"]]
    assert "ziel/Transfer source.typ" in paths

    menu_for("ziel/Transfer source.typ").locator("button").filter(has_text="Copy to").first.hover()
    page.locator("#submenu button").filter(has_text="Transfer target").click()
    if page.locator("#modal").is_visible():
        page.click("#mYes")
    expect(page.locator("#modal")).to_be_hidden()
    for _ in range(50):
        copied = [e["path"] for e in page.request.get(f"/api/projects/{target_pid}").json()["entries"]]
        if any(p.endswith("Transfer source.typ") for p in copied):
            break
        page.wait_for_timeout(100)
    assert any(p.endswith("Transfer source.typ") for p in copied), copied


def test_read_only_member_can_still_copy_entries_out_of_a_shared_project(page, browser, base_url):
    register(page, "e2e_ro_owner")
    create_doc(page, "Shared source")
    pid = _pid(page)
    assert put_file(page.request, pid, "layout.typ", "#let a = 1").ok
    other = browser.new_context(base_url=base_url, locale="en-US")
    try:
        peer = other.new_page()
        register(peer, "e2e_ro_reviewer")
        assert peer.request.post("/api/projects", data={"title": "Reviewer own"}).ok  # somewhere to copy to
        assert page.request.post(f"/api/projects/{pid}/members", data={"username": "e2e_ro_reviewer", "role": "reviewer"}).ok
        peer.reload()
        peer.wait_for_function("window.__booted === true")
        open_entry(peer, "Shared source")
        for name in ("Shared source.typ", "layout.typ"):
            row = tree_row(peer, name)
            row.hover()
            row.locator("button[data-side-menu]").click()
            menu = peer.locator("#menu")
            expect(menu.locator("button").filter(has_text="Copy to")).to_have_count(1)
            expect(menu.locator("button").filter(has_text="Move to")).to_have_count(0)
            expect(menu.locator("button").filter(has_text="Rename")).to_have_count(0)
            peer.keyboard.press("Escape")
    finally:
        other.close()


def test_folder_copy_to_another_project_is_rolled_back_when_an_entry_conflicts(page):
    register(page, "e2e_folder_rollback")
    create_doc(page, "Source doc")
    pid = next(d["project_id"] for d in page.request.get("/api/docs").json()["own"] if d["title"] == "Source doc")
    target = page.request.post("/api/projects", data={"title": "Rollback target"}).json()["id"]
    assert put_file(page.request, pid, "util.typ", "source").ok
    assert put_file(page.request, target, "util.typ", "other").ok
    assert page.request.post(f"/api/projects/{pid}/docs", data={"title": "A ok", "folder": "src", "content": "fine"}).ok
    assert page.request.post(f"/api/projects/{pid}/docs", data={"title": "B needs util", "folder": "src", "content": '#include "/util.typ"'}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")

    row = tree_row(page, "src")
    row.hover()
    row.locator("button[data-side-menu]").click()
    page.locator("#menu button").filter(has_text="Copy to").first.hover()
    page.locator("#submenu button").filter(has_text="Rollback target").click()
    page.wait_for_timeout(1500)
    payload = page.request.get(f"/api/projects/{target}").json()
    assert [e["path"] for e in payload["entries"]] == ["util.typ"]  # the finished first copy was undone
    assert "src" not in payload["folders"]
    assert file_text(page.request, target, "util.typ") == "other"


def test_a_stale_sidebar_list_never_closes_a_fresh_document(page):
    register(page, "e2e_stale_list")
    create_doc(page, "Stale list A")
    held = {}

    def hold_list(route):
        if "route" in held:
            route.continue_()
            return
        held["response"] = route.fetch()
        held["route"] = route

    page.route("**/api/docs", hold_list)
    assert page.request.post("/api/templates", data={"name": "stale.typ", "content": "= Stale"}).ok
    for _ in range(120):
        if "route" in held:
            break
        page.wait_for_timeout(50)
    assert held.get("route"), "the sidebar refresh never asked for the list"

    create_doc(page, "Stale list B")
    expect(page.locator("#title")).to_have_text("Stale list B")

    held["route"].fulfill(response=held["response"])
    page.unroute("**/api/docs")
    page.wait_for_timeout(1500)
    expect(page.locator("#title")).to_have_text("Stale list B")


def test_a_sidebar_repaint_keeps_keyboard_focus_on_the_row(page):
    register(page, "e2e_side_focus")
    create_doc(page, "Focus row")
    row = tree_row(page, "Focus row.typ")
    more = row.locator("button[data-side-menu]")
    more.focus()
    more.press("ArrowDown")
    expect(page.locator("#menu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(more).to_be_focused()

    assert put_file(page.request, _pid(page), "focus-refresh.typ", "x").ok
    page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(tree_row(page, "focus-refresh.typ")).to_be_visible()
    expect(more).to_be_focused()
