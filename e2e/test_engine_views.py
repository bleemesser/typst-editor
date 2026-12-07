"""Views drawn by the Typst engine: in-place repaints, PNG export and the public read view."""
import struct
import time
from pathlib import Path

from helpers import create_doc, put_source, register
from playwright.sync_api import expect

PREVIEW_TIMEOUT = 60_000
PAGE = '#set page(fill: none, width: 200pt, height: 100pt)\n'

CLEAR_JS = """() => {
  const c = document.querySelector('#preview .pvPage[data-done] canvas')
  if (!c || c.width < 32) return false
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data
  for (let i = 3; i < d.length; i += 4) if (d[i]) return false
  return true
}"""


def _doc_id(page, title):
    return next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == title)['id']


def test_transparent_page_repaints_clean(page):
    register(page, 'e2e_engine_clear')
    create_doc(page, 'Clear doc')
    put_source(page, PAGE + 'Ghost text here')
    expect(page.locator('#preview .pvPage[data-done] canvas').first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    page.wait_for_function(f"() => !({CLEAR_JS})()", timeout=PREVIEW_TIMEOUT)
    put_source(page, PAGE)
    # same page size: the new raster paints over the old canvas, which must not show the old text
    page.wait_for_function(CLEAR_JS, timeout=PREVIEW_TIMEOUT)


def test_png_export_ignores_preview_zoom(page):
    register(page, 'e2e_engine_png')
    create_doc(page, 'Png doc')
    put_source(page, '#set page(width: 200pt, height: 100pt)\nPicture')
    expect(page.locator('#preview .pvPage[data-done] canvas').first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    page.evaluate("window.previewZoom.set(50)")
    page.evaluate("document.getElementById('dlPng').click()")
    with page.expect_download(timeout=30_000) as dl:
        page.locator('#exportPop .expAct button.primary').click()
    data = Path(dl.value.path()).read_bytes()
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    width, height = struct.unpack('>II', data[16:24])
    assert (width, height) == (400, 200)  # 2 px per point, not the zoomed preview


def test_read_view_renders_with_engine(page, browser, base_url):
    register(page, 'e2e_engine_read')
    create_doc(page, 'Read doc')
    put_source(page, '#set page(width: 200pt, height: 100pt)\nShared words')
    doc = _doc_id(page, 'Read doc')
    token = page.request.post(f'/api/docs/{doc}/read-token', data={}).json()['token']
    deadline = time.time() + 30
    while 'Shared words' not in page.request.get(f'/api/r/{token}').json().get('content', ''):
        assert time.time() < deadline, 'document never saved'
        time.sleep(0.5)
    ctx = browser.new_context(base_url=base_url, locale='en-US', device_scale_factor=2)
    reader = ctx.new_page()
    try:
        reader.goto(f'/?read={token}')
        canvas = reader.locator('#readView canvas.readPage').first
        expect(canvas).to_be_visible(timeout=PREVIEW_TIMEOUT)
        # 1.25 CSS px per point at dpr 2
        reader.wait_for_function("() => document.querySelector('#readView canvas.readPage').width === 500", timeout=PREVIEW_TIMEOUT)
        assert reader.evaluate('() => window.pdfjsLib === undefined')
        with reader.expect_download(timeout=30_000) as dl:
            reader.locator('#readView .readActs button').filter(has_text='PDF').click()
        assert Path(dl.value.path()).read_bytes()[:4] == b'%PDF'
    finally:
        ctx.close()
