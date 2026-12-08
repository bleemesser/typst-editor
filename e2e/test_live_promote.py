"""Promoting a live module keeps the typing its room never got: the tab merges it into the new document."""
import re

from playwright.sync_api import expect

from e2e.helpers import put_file, register


def test_promote_merges_unsent_module_typing(page, base_url):
    register(page, "promo_alice")
    api = page.request
    pid = api.post("/api/projects", data={"title": "Promo"}).json()["id"]
    did = api.post(f"/api/projects/{pid}/docs", data={"title": "Main", "content": '#include "chapter.typ"\n'}).json()["id"]
    assert put_file(api, pid, "chapter.typ", "Chapter one").ok
    held = {"drop": False}

    def route(ws):
        server = ws.connect_to_server()
        ws.on_message(lambda m: None if held["drop"] else server.send(m))
    page.route_web_socket(re.compile(r".*/ws/file/.*"), route)
    page.reload()
    page.wait_for_function("window.__booted === true")
    group = page.locator("aside .project-group").filter(has_text="Promo").first
    group.locator(f'[data-package-key="document:{did}:"]').click()
    expect(page.locator("#title")).to_have_text("Main")
    group.locator('[data-package-key="file::chapter.typ"]').click()
    expect(page.locator("#cm .cm-content")).to_have_text("Chapter one")
    page.wait_for_timeout(300)

    held["drop"] = True  # from here the module room hears nothing from this tab
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+End")
    assert page.evaluate("(t) => document.execCommand('insertText', false, t)", " late")
    page.wait_for_timeout(300)
    r = api.post(f"/api/projects/{pid}/files-promote", data={"path": "chapter.typ"})
    assert r.ok, r.text()
    new = r.json()["doc_id"]
    for _ in range(75):
        if api.get(f"/api/docs/{new}").json()["content"] == "Chapter one late":
            break
        page.wait_for_timeout(200)
    assert api.get(f"/api/docs/{new}").json()["content"] == "Chapter one late"
    expect(page.locator("#cm .cm-content")).to_have_text("Chapter one late")
