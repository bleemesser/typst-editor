"""The active file is revealed in the tree: on open, after a reload and from the breadcrumb."""
import re

from helpers import create_doc, put_file, register, show_panel
from playwright.sync_api import expect


def _in_view(page, path: str) -> bool:
    return page.evaluate(
        """(path) => {
            const row = [...document.querySelectorAll('#own .trow')].find(r => r.dataset.path === path)
            if (!row) return false
            const a = row.getBoundingClientRect(), b = document.getElementById('nav').getBoundingClientRect()
            return a.top >= b.top - 1 && a.bottom <= b.bottom + 1
        }""",
        path,
    )


def test_reload_reveals_a_deep_file_below_the_fold(page):
    register(page, "e2e_reveal")
    create_doc(page, "Reveal")
    pid = page.evaluate("() => teNav.navPid()")
    for i in range(40):
        assert put_file(page.request, pid, f"aaa/filler-{i:02d}.typ", f"= {i}\n").ok
    assert put_file(page.request, pid, "zz/deep/target.typ", "= Target\n").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    expect(page.locator('#own .trow[data-path="zz"]')).to_have_count(1)  # the project list has arrived
    page.evaluate("() => teNav.openEntry(teNav.currentProject(), teNav.navEntry(teNav.currentProject(), 'zz/deep/target.typ'))")
    expect(page.locator("#tabs")).to_contain_text("target.typ")
    expect(page.locator('#own .trow[data-path="zz/deep/target.typ"]')).to_have_class(re.compile(r"\bcur\b"))
    page.wait_for_function("() => document.querySelector('#own .trow.cur') !== null")
    assert _in_view(page, "zz/deep/target.typ")

    page.locator("#nav").evaluate("n => { n.scrollTop = 0 }")
    page.locator("#tabs .tab", has_text="Reveal.typ").first.click()  # the document sits after 40 rows of folder content
    page.reload()
    page.wait_for_function("window.__booted === true")
    expect(page.locator('#own .trow[data-path="Reveal.typ"]')).to_have_class(re.compile(r"\bcur\b"))
    page.wait_for_function(
        """() => { const r = document.querySelector('#own .trow.cur'), n = document.getElementById('nav')
                   if (!r) return false
                   const a = r.getBoundingClientRect(), b = n.getBoundingClientRect()
                   return a.top >= b.top - 1 && a.bottom <= b.bottom + 1 }"""
    )


def test_folded_folder_opens_when_its_file_becomes_active(page):
    register(page, "e2e_reveal_fold")
    create_doc(page, "Fold")
    pid = page.evaluate("() => teNav.navPid()")
    assert put_file(page.request, pid, "parts/one.typ", "= One\n").ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    show_panel(page, "files")
    folder = page.locator('#own .trow[data-path="parts"]')
    folder.click()
    expect(folder).to_have_attribute("aria-expanded", "false")
    page.keyboard.press("ControlOrMeta+p")
    page.keyboard.type("one.typ")
    page.keyboard.press("Enter")
    expect(page.locator("#tabs")).to_contain_text("one.typ")
    expect(page.locator('#own .trow[data-path="parts"]')).to_have_attribute("aria-expanded", "true")
    expect(page.locator('#own .trow[data-path="parts/one.typ"]')).to_be_visible()


def test_breadcrumb_names_the_project_and_shows_it_in_the_tree(page):
    register(page, "e2e_reveal_crumb")
    create_doc(page, "Crumb")
    crumbs = page.locator("#crumbs")
    expect(crumbs).to_be_visible()
    expect(crumbs.locator(".crumbProject")).to_have_text("Crumb")
    page.click("#navToggle")
    crumbs.locator(".crumbProject").click()
    expect(page.locator("#own .trow.cur")).to_be_visible()
