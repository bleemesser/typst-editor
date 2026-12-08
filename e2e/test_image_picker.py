"""Insert > Image from project: thumbnails, search, upload new, and #image("<relative path>") at the cursor."""
from playwright.sync_api import expect

from e2e.helpers import file_paths, put_file, register

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc0000003010100c9fe92ef0000000049454e44ae426082")


def open_doc(page, user, doc):
    page.evaluate("([u, d]) => sessionStorage.setItem('typst_last_doc', JSON.stringify({ user: u, id: d }))", [user, doc])
    page.reload()
    page.wait_for_function("window.__booted === true && window.__docSynced === true")


def _setup(page, user):
    api = page.request
    pid = api.post("/api/projects", data={"title": "Pics"}).json()["id"]
    for name in ("figures/cat.png", "figures/dog.png", "logo.png"):
        assert put_file(api, pid, name, PNG).ok
    assert put_file(api, pid, "notes.txt", "x").ok
    doc = api.post(f"/api/projects/{pid}/docs", data={"title": "Main", "content": "Hello\n", "folder": "ch"}).json()["id"]
    open_doc(page, user, doc)
    return pid


def test_picker_lists_images_filters_and_inserts_a_relative_path(page):
    register(page, "pick_img")
    _setup(page, "pick_img")
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+End")
    page.evaluate("document.getElementById('imgBtn').click()")  # the toolbar may fold it into a menu
    picker = page.locator("#imgPicker")
    expect(picker).to_be_visible()
    expect(picker.locator(".ipTile")).to_have_count(3)  # images only, no text files
    picker.locator(".ipSearch").fill("dog")
    expect(picker.locator(".ipTile")).to_have_count(1)
    picker.locator(".ipSearch").press("ArrowDown")
    page.keyboard.press("Enter")
    expect(picker).to_have_count(0)
    expect(page.locator("#cm .cm-content")).to_contain_text('#image("/figures/dog.png")')  # outside the document's folder: from the project root


def test_picker_upload_new_goes_to_the_asset_folder(page):
    register(page, "pick_up")
    pid = _setup(page, "pick_up")
    page.click("#cm .cm-content")
    page.evaluate("document.getElementById('imgBtn').click()")  # the toolbar may fold it into a menu
    with page.expect_file_chooser() as chooser:
        page.locator("#imgPicker .ipFoot button").first.click()
    chooser.value.set_files(files=[{"name": "new.png", "mimeType": "image/png", "buffer": PNG}])
    expect(page.locator("#cm .cm-content")).to_contain_text('#image("/figures/new.png")')  # figures/ is the first asset folder
    assert "figures/new.png" in file_paths(page.request, pid)


def test_escape_closes_and_empty_project_says_so(page):
    register(page, "pick_none")
    api = page.request
    pid = api.post("/api/projects", data={"title": "Empty"}).json()["id"]
    doc = api.post(f"/api/projects/{pid}/docs", data={"title": "Solo", "content": "x"}).json()["id"]
    open_doc(page, "pick_none", doc)
    page.evaluate("document.getElementById('imgBtn').click()")  # the toolbar may fold it into a menu
    expect(page.locator("#imgPicker .ipEmpty")).to_have_text("This project has no images yet")
    page.keyboard.press("Escape")
    expect(page.locator("#imgPicker")).to_have_count(0)
