"""Span sync: preview clicks land on the exact letter through compiler spans, cursor follow, packages, worker exports."""
import re
import urllib.request
from pathlib import Path

import pytest
from helpers import create_doc, doc_project, put_file, put_source, register
from playwright.sync_api import expect

PREVIEW_TIMEOUT = 60_000

MAIN = '''= Span test

Lead words then WWWWWW and a tail.

$ a + Q = b $

#include "part.typ"
'''
PART = '''Chapter words then KKKKKK end.
'''

ITEM_JS = """([needle, key]) => {
  const pages = window.__pvTexts() || []
  for (let pi = 0; pi < pages.length; pi++) for (const it of pages[pi] || []) {
    if (!it.src || it.src.key !== key) continue
    if (needle.at != null ? it.src.at <= needle.at && needle.at < it.src.at + Math.max(1, it.s.length) : it.s.includes(needle.text)) return { pi, it }
  }
  return null
}"""


def _status(page):
    m = re.match(r"Ln (\d+):(\d+)", page.locator('#pos').inner_text())
    assert m, 'status line has no position'
    return int(m.group(1)), int(m.group(2))


def _click_item(page, pi, it, frac):
    canvas = page.locator(f'#preview .pvPage[data-page="{pi + 1}"] canvas')
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    x = box['x'] + (it['x0'] + it['w'] * frac) / it['vw'] * box['width']
    y = box['y'] + it['y'] / it['vh'] * box['height']
    page.mouse.click(x, y)


def _setup(page, slug):
    register(page, slug)
    create_doc(page, 'Span doc')
    doc = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Span doc')
    assert put_file(page.request, doc_project(page.request, doc['id']), 'part.typ', PART).ok
    page.reload()
    page.wait_for_function('window.__booted === true')
    page.locator('aside .doc.sub', has_text='Span doc').first.click()
    put_source(page, MAIN)
    expect(page.locator('#preview .pvPage[data-done] canvas').first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    page.wait_for_function(ITEM_JS, arg=[{'text': 'KKKKKK'}, 'part.typ'], timeout=PREVIEW_TIMEOUT)


def test_click_lands_on_the_exact_letter_in_main_include_and_math(page):
    _setup(page, 'e2e_span_click')

    hit = page.evaluate(ITEM_JS, [{'text': 'WWWWWW'}, ''])
    assert hit, 'no span anchor for WWWWWW'
    k = hit['it']['s'].index('WWWWWW')
    n = len(hit['it']['s'])
    _click_item(page, hit['pi'], hit['it'], (k + 2.5) / n)  # middle of the third W
    line_no = MAIN.split('\n').index('Lead words then WWWWWW and a tail.') + 1
    col0 = 'Lead words then WWWWWW and a tail.'.index('WWWWWW')
    expect(page.locator('#pos')).to_contain_text(f'Ln {line_no}:', timeout=10_000)
    ln, col = _status(page)
    assert col - 1 in (col0 + 2, col0 + 3), f'clicked the third W, caret at col {col}'

    q_at = MAIN.index('Q')
    hit = page.evaluate(ITEM_JS, [{'at': q_at}, ''])
    assert hit, 'no span anchor for the math glyph Q'
    _click_item(page, hit['pi'], hit['it'], 0.5)
    q_line = MAIN[:q_at].count('\n') + 1
    expect(page.locator('#pos')).to_contain_text(f'Ln {q_line}:', timeout=10_000)
    ln, col = _status(page)
    q_col = q_at - MAIN.rfind('\n', 0, q_at) - 1
    assert col - 1 in (q_col, q_col + 1), f'math glyph Q at col {q_col + 1}, caret at {col}'

    hit = page.evaluate(ITEM_JS, [{'text': 'KKKKKK'}, 'part.typ'])
    k = hit['it']['s'].index('KKKKKK')
    n = len(hit['it']['s'])
    _click_item(page, hit['pi'], hit['it'], (k + 1.5) / n)  # middle of the second K
    expect(page.locator('#cm .cm-content')).to_contain_text('Chapter words then KKKKKK', timeout=10_000)
    ln, col = _status(page)
    k0 = PART.index('KKKKKK')
    assert ln == 1 and col - 1 in (k0 + 1, k0 + 2), f'clicked the second K in part.typ, caret at {ln}:{col}'


def test_cursor_follow_reaches_the_right_page(page):
    register(page, 'e2e_span_follow')
    create_doc(page, 'Follow doc')
    src = '\n\n#pagebreak()\n\n'.join(f'= Page {i}\n\nFollowMarker{i}zz body.' for i in range(1, 9))
    put_source(page, src)
    expect(page.locator('#preview .pvPage')).to_have_count(8, timeout=PREVIEW_TIMEOUT)
    page.wait_for_function(ITEM_JS, arg=[{'text': 'FollowMarker7zz'}, ''], timeout=PREVIEW_TIMEOUT)
    page.click('#cm .cm-content')
    page.keyboard.press('ControlOrMeta+End')  # page 8, then six lines up to the marker of page 7
    for _ in range(6):
        page.keyboard.press('ArrowUp')
    want = src.split('\n').index('FollowMarker7zz body.') + 1
    expect(page.locator('#pos')).to_contain_text(f'Ln {want}:')
    page.wait_for_function("""() => {
      const pv = document.getElementById('preview'), s = pv.querySelector('.pvPage[data-page="7"]')
      const pr = pv.getBoundingClientRect(), sr = s.getBoundingClientRect()
      return sr.top < pr.top + pr.height / 2 && sr.bottom > pr.top + pr.height / 2
    }""", timeout=10_000)


def _online():
    try:
        urllib.request.urlopen('https://packages.typst.org/preview/index.json', timeout=5)
        return True
    except OSError:
        return False


def test_preview_package_compiles(page):
    if not _online():
        pytest.skip('packages.typst.org is not reachable')
    register(page, 'e2e_span_pkg')
    create_doc(page, 'Package doc')
    put_source(page, '#import "@preview/example:0.1.0": add\n\nSum is #add(2, 3).')
    expect(page.locator('#preview .pvPage[data-done] canvas').first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    page.wait_for_function(ITEM_JS, arg=[{'text': 'Sum is'}, ''], timeout=PREVIEW_TIMEOUT)
    expect(page.locator('#eBadge')).to_be_hidden()


@pytest.mark.parametrize('fmt,magic', [('pdf', b'%PDF'), ('svg', b'<svg')])
def test_client_export_runs_through_the_worker(page, fmt, magic):
    register(page, f'e2e_span_exp_{fmt}')
    create_doc(page, 'Export doc')
    put_source(page, '= Export me\n\nBody text.')
    expect(page.locator('#preview .pvPage[data-done] canvas').first).to_be_visible(timeout=PREVIEW_TIMEOUT)
    page.evaluate(f"document.getElementById('dl{fmt.capitalize()}').click()")
    with page.expect_download(timeout=30_000) as dl:
        page.locator('#exportPop .expAct button.primary').click()
    data = Path(dl.value.path()).read_bytes()
    assert magic in data[:400], data[:80]
