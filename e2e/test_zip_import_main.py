"""A ZIP import opens its main document, not the first helper file it holds."""
import io
import zipfile

from playwright.sync_api import expect

from e2e.helpers import register


def _zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("appendix.typ", "= Appendix\n")
        z.writestr("main.typ", '#import "template.typ": conf\n#include "chapters/intro.typ"\n= Main text\n')
        z.writestr("template.typ", "#let conf(body) = body\n")
        z.writestr("chapters/intro.typ", "= Intro\n")
        z.writestr("figures/logo.png", b"\x89PNG\r\n\x1a\n")
    return buf.getvalue()


def test_zip_import_opens_main(page):
    register(page, "zip_main")
    page.locator("#docPick").set_input_files(files=[{"name": "Paper.zip", "mimeType": "application/zip", "buffer": _zip()}])
    expect(page.locator("#mHead")).to_contain_text("Paper")
    page.click("#mYes")
    expect(page.locator("#title")).to_have_text("main")
    page.wait_for_function("window.__docSynced === true")
    expect(page.locator("#cm .cm-content")).to_contain_text("= Main text")
    projects = page.request.get("/api/projects").json()
    project = next(p for p in (projects if isinstance(projects, list) else projects.get("projects", [])) if p["title"] == "Paper")
    assert page.request.get(f"/api/projects/{project['id']}").json()["main_path"] == "main.typ"
