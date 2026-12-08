"""Menubar: grouped submenus keep File, Edit, View and Help compact."""
import re

from helpers import create_doc, register
from playwright.sync_api import expect


def _labels(page, panel="#menu"):
    return page.locator(f"{panel} button .lb, {panel} a .lb").all_text_contents()


def _close(page):
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")


def test_checkable_rows_keep_the_menu_open(page):
    register(page, "e2e_menu_keep_open")
    create_doc(page, "Menu keep open")
    menu = page.locator("#menu")
    sub = page.locator("#submenu")

    page.locator('#menubar [data-menu="view"]').click()
    menu.locator("button").filter(has_text="View mode").click()
    expect(sub).to_be_visible()
    page.evaluate("window.__modeRow = [...document.querySelectorAll('#menu button')].find(b => b.textContent.trim() === 'View mode')")
    sub.get_by_role("menuitemcheckbox", name="Editor only").click()
    expect(menu).to_be_visible()
    expect(sub).to_be_visible()
    expect(sub.get_by_role("menuitemcheckbox", name="Editor only")).to_have_attribute("aria-checked", "true")
    assert page.evaluate("window.__modeRow === [...document.querySelectorAll('#menu button')].find(b => b.textContent.trim() === 'View mode')")
    assert page.evaluate("window.__modeRow.classList.contains('sub-open')")

    sub.get_by_role("menuitemcheckbox", name="Editor and preview").click()
    expect(sub).to_be_visible()
    expect(sub.get_by_role("menuitemcheckbox", name="Editor and preview")).to_have_attribute("aria-checked", "true")

    # A programmatic click does not focus the row (Safari leaves focus on body): ticks must still follow the panel.
    page.evaluate("document.activeElement && document.activeElement.blur()")
    sub.get_by_role("menuitemcheckbox", name="Editor only").evaluate("el => el.click()")
    expect(sub.get_by_role("menuitemcheckbox", name="Editor only")).to_have_attribute("aria-checked", "true")
    expect(sub.get_by_role("menuitemcheckbox", name="Editor and preview")).to_have_attribute("aria-checked", "false")
    expect(menu).to_be_visible()
    expect(sub).to_be_visible()
    expect(menu.locator("button").filter(has_text="Preview options")).to_be_disabled()  # parent row follows the new mode
    sub.get_by_role("menuitemcheckbox", name="Editor and preview").evaluate("el => el.click()")  # split keeps preview rows enabled below
    expect(sub.get_by_role("menuitemcheckbox", name="Editor and preview")).to_have_attribute("aria-checked", "true")
    expect(menu.locator("button").filter(has_text="Preview options")).to_be_enabled()
    _close(page)

    page.locator('#menubar [data-menu="view"]').click()
    menu.locator("button").filter(has_text="Preview options").click()
    expect(sub).to_be_visible()
    follow = sub.get_by_role("menuitemcheckbox", name="Follow cursor and scrolling")
    expect(follow).to_have_attribute("aria-checked", "true")
    follow.click()
    expect(menu).to_be_visible()
    expect(sub).to_be_visible()
    expect(follow).to_have_attribute("aria-checked", "false")
    _close(page)

    page.locator('#menubar [data-menu="view"]').click()
    menu.locator("button").filter(has_text="Appearance").click()
    expect(sub).to_be_visible()
    sub.get_by_role("menuitemcheckbox", name="Dark theme").click()
    expect(menu).to_be_visible()
    expect(sub).to_be_visible()
    expect(sub.get_by_role("menuitemcheckbox", name="Dark theme")).to_have_attribute("aria-checked", "true")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_sidebar_row_stays_open_without_a_tick(page):
    register(page, "e2e_menu_sidebar")
    create_doc(page, "Menu sidebar")
    menu = page.locator("#menu")

    page.locator('#menubar [data-menu="view"]').click()
    row = menu.locator("button").filter(has_text="Toggle sidebar")
    expect(row).to_be_visible()
    expect(row.locator(".chk")).to_have_count(0)
    row.click()

    expect(menu).to_be_visible()
    expect(page.locator("body")).to_have_class(re.compile(r"\bnoside\b"))
    row = menu.locator("button").filter(has_text="Toggle sidebar")
    expect(row).to_be_visible()
    expect(row.locator(".chk")).to_have_count(0)
    row.click()

    expect(menu).to_be_visible()
    expect(page.locator("body")).not_to_have_class(re.compile(r"\bnoside\b"))


def test_preview_zoom_is_a_slider_in_its_own_submenu(page):
    register(page, "e2e_menu_zoom")
    create_doc(page, "Menu zoom")
    page.locator('#menubar [data-menu="view"]').click()
    menu = page.locator("#menu")
    sub = page.locator("#submenu")

    menu.locator("button").filter(has_text="Preview options").click()
    expect(sub).to_be_visible()
    slider = sub.locator(".mRange input[type=range]")
    expect(sub.locator(".mRange .lb")).to_have_text("Zoom")
    expect(slider).to_have_attribute("aria-label", "Preview zoom")
    assert "Zoom in" not in _labels(page, "#submenu")
    assert "Zoom out" not in _labels(page, "#submenu")

    slider.evaluate("el => { el.value = '150'; el.dispatchEvent(new Event('input', { bubbles: true })) }")
    expect(slider).to_have_value("150")
    expect(page.locator("#zoomV")).to_have_text("150%")
    expect(menu).to_be_visible()
    expect(sub).to_be_visible()
    assert page.evaluate("localStorage.getItem('typst_pv')") == "150"


def test_font_size_is_a_slider_in_its_own_submenu(page):
    register(page, "e2e_menu_font")
    create_doc(page, "Menu font")
    page.locator('#menubar [data-menu="view"]').click()
    menu = page.locator("#menu")
    sub = page.locator("#submenu")

    expect(menu.locator(".mRange")).to_have_count(0)
    menu.locator("button").filter(has_text="Editor font size").click()
    expect(sub).to_be_visible()
    slider = sub.locator(".mRange input[type=range]")

    expect(sub.locator(".mRange .lb")).to_have_text("Size")
    expect(slider).to_have_attribute("aria-label", "Editor font size")
    expect(slider).to_have_value("14")
    slider.focus()
    page.keyboard.press("ArrowRight")
    expect(slider).to_have_value("15")
    expect(menu).to_be_visible()
    expect(sub).to_be_visible()
    assert page.evaluate("localStorage.getItem('typst_ed')") == "15"
    assert page.evaluate("getComputedStyle(document.getElementById('cmWrap')).getPropertyValue('--ed').trim()") == "15px"
    page.keyboard.press("Escape")  # back out of the submenu only, like any other submenu row
    expect(sub).to_be_hidden()
    expect(menu).to_be_visible()


def test_home_button_returns_to_welcome(page):
    register(page, "e2e_home_button")
    create_doc(page, "Home doc")
    expect(page.locator("#welcome")).to_be_hidden()
    page.locator('.sbRail [data-rail="home"]').click()
    expect(page.locator("#welcome")).to_be_visible()
    expect(page.locator('[data-rail="help"]')).to_have_count(0)
