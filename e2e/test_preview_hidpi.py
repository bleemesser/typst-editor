"""Preview raster follows zoom and devicePixelRatio, so pages stay sharp on HiDPI screens."""
from helpers import create_doc, register
from playwright.sync_api import expect

PREVIEW_TIMEOUT = 60_000

RATIO_JS = """() => {
  const c = document.querySelector('#preview .pvPage[data-done] canvas')
  return c ? c.width / c.getBoundingClientRect().width : 0
}"""


def _sharp(page):
    # at least one backing pixel per device pixel (dpr 2)
    page.wait_for_function(f"() => ({RATIO_JS})() >= 1.95", timeout=PREVIEW_TIMEOUT)


def test_hidpi_raster_tracks_zoom(browser, base_url):
    ctx = browser.new_context(base_url=base_url, locale="en-US", device_scale_factor=2)
    ctx.set_default_timeout(15_000)
    page = ctx.new_page()
    try:
        register(page, "e2e_hidpi")
        create_doc(page, "HiDPI doc")
        page.click("#cm .cm-content")
        page.keyboard.press("ControlOrMeta+A")
        page.keyboard.type("= Sharp\n\nSome body text.")
        expect(page.locator("#preview .pvPage[data-done] canvas").first).to_be_visible(timeout=PREVIEW_TIMEOUT)
        _sharp(page)
        page.evaluate("window.previewZoom.set(200)")
        _sharp(page)
        page.evaluate("window.previewZoom.set(50)")
        _sharp(page)
    finally:
        ctx.close()
