"""The trash peek shows a trashed document's text read-only, with Restore."""
from playwright.sync_api import expect

from e2e.helpers import register


def test_trash_peek_shows_the_document_text(page):
    register(page, "trash_peek")
    api = page.request
    pid = api.post("/api/projects", data={"title": "Peek"}).json()["id"]
    api.post(f"/api/projects/{pid}/docs", data={"title": "Keep", "content": "kept"})
    gone = api.post(f"/api/projects/{pid}/docs", data={"title": "Old draft", "content": "= Gone but readable"}).json()["id"]
    assert api.delete(f"/api/docs/{gone}").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.click('.railTabs [data-rail="trash"]')
    page.locator("#trash .doc", has_text="Old draft").first.click()
    expect(page.locator("#mCard .peekText")).to_have_text("= Gone but readable")
    page.click("#mYes")  # Restore
    expect(page.locator("#title")).to_have_text("Old draft")
