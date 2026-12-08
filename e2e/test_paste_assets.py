"""Pasted images land in the first asset folder, named after the text they go into."""
from playwright.sync_api import expect

from e2e.helpers import file_paths, put_file, register
from e2e.test_image_picker import PNG, open_doc

PASTE = """async () => {
  const bytes = Uint8Array.from(atob(%r), c => c.charCodeAt(0))
  const data = new DataTransfer()
  data.items.add(new File([bytes], 'image.png', { type: 'image/png' }))
  document.querySelector('#cm .cm-content').dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }))
}"""


def _paste(page):
    import base64
    page.evaluate(PASTE % base64.b64encode(PNG).decode())


def test_paste_goes_to_images_folder_with_numbered_names(page):
    register(page, "paste_img")
    api = page.request
    pid = api.post("/api/projects", data={"title": "Paste"}).json()["id"]
    assert put_file(api, pid, "images/old.png", PNG).ok
    assert put_file(api, pid, "images/Report-1.png", PNG).ok  # taken: the next free number wins
    doc = api.post(f"/api/projects/{pid}/docs", data={"title": "Report", "content": "Hi\n", "folder": "text"}).json()["id"]
    open_doc(page, "paste_img", doc)
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+End")
    _paste(page)
    expect(page.locator("#cm .cm-content")).to_contain_text('#image("/images/Report-2.png", width: 80%)')
    assert "images/Report-2.png" in file_paths(api, pid)


def test_paste_without_asset_folder_uses_the_text_folder(page):
    register(page, "paste_here")
    api = page.request
    pid = api.post("/api/projects", data={"title": "Paste2"}).json()["id"]
    doc = api.post(f"/api/projects/{pid}/docs", data={"title": "Notes", "content": "Hi\n", "folder": "ch"}).json()["id"]
    open_doc(page, "paste_here", doc)
    page.click("#cm .cm-content")
    _paste(page)
    expect(page.locator("#cm .cm-content")).to_contain_text('#image("Notes-1.png", width: 80%)')
    assert "ch/Notes-1.png" in file_paths(api, pid)
