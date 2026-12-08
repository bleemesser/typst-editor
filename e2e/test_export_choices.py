"""The export dialog names PDF standards and PNG resolutions in words and still sends the server codes."""
from playwright.sync_api import expect

from e2e.helpers import register
from e2e.test_image_picker import open_doc


def test_pdf_standard_labels_and_code(page):
    register(page, "exp_labels")
    doc = page.request.post("/api/docs/create", data={"title": "Exp", "content": "= Hi"}).json()["id"]
    open_doc(page, "exp_labels", doc)
    page.wait_for_function("!document.getElementById('dlPdf').disabled", timeout=30_000)  # export waits for the engine
    page.evaluate("document.getElementById('dlPdf').click()")
    choice = page.locator("#expStd")
    expect(choice).to_have_text("Standard (fast, in browser)")
    expect(page.locator("#expStdHint")).to_contain_text("server")
    choice.click()
    options = page.locator("#expStdList [role=option]")
    expect(options).to_have_count(9)
    labels = options.all_inner_texts()
    assert "PDF/A-2b (recommended for archiving)" in labels and "PDF/UA-1 (tagged, accessible)" in labels
    assert not any(label in ("a-2b", "ua-1", "1.7") for label in labels)
    expect(page.locator("#expStdList .expGroupHead")).to_have_text(["PDF version", "Archival (PDF/A)", "Accessible"])
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")  # keyboard: two down from the default is PDF 2.0
    expect(choice).to_have_text("PDF 2.0")
    choice.click()
    options.filter(has_text="PDF/A-2b").click()
    expect(page.locator("#expStdHint")).to_contain_text("Long-term archiving")
    sent = []

    def grab(route):
        sent.append(route.request.url)
        route.fulfill(status=200, body=b"%PDF-1.7", headers={"content-type": "application/pdf"})
    page.route("**/export?*", grab)
    with page.expect_download():
        page.locator("#exportPop .expAct button").click()
    assert "pdf_standard=a-2b" in sent[0]


def test_png_resolution_labels(page):
    register(page, "exp_png")
    doc = page.request.post("/api/docs/create", data={"title": "Png", "content": "= Hi"}).json()["id"]
    open_doc(page, "exp_png", doc)
    page.wait_for_function("!document.getElementById('dlPdf').disabled", timeout=30_000)
    page.evaluate("document.getElementById('dlPng').click()")
    page.locator("#expPpi").click()
    expect(page.locator("#expPpiList [role=option]")).to_have_text(["Default (screen)", "72 ppi (web)", "144 ppi (retina)", "200 ppi", "300 ppi (print)"])
    page.keyboard.press("Escape")
    expect(page.locator("#expPpiList")).to_be_hidden()
    expect(page.locator("#exportPop")).to_be_visible()
