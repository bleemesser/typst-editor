"""Settings trigger: the avatar at the foot of the rail opens the dialog, open or folded."""
from helpers import create_doc, register
from playwright.sync_api import expect


def test_rail_avatar_opens_settings_with_the_panel_open(page):
    register(page, "e2e_settings_area")
    create_doc(page, "Settings doc")
    rail = page.locator("#railAv")
    pop = page.locator("#setPop")
    expect(rail).to_have_attribute("aria-haspopup", "dialog")
    rail.click()
    expect(pop).to_be_visible()
    expect(rail).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(pop).not_to_be_visible()
    expect(rail).to_have_attribute("aria-expanded", "false")


def test_collapsed_rail_avatar_opens_settings(page):
    register(page, "e2e_settings_rail")
    create_doc(page, "Settings rail doc")
    page.click("#navToggle")
    rail = page.locator("#railAv")
    pop = page.locator("#setPop")
    expect(rail).to_be_visible()
    expect(rail).to_have_attribute("aria-expanded", "false")
    box = rail.bounding_box()
    assert box
    page.click("#railAv")
    expect(pop).to_be_visible()
    expect(rail).to_have_attribute("aria-expanded", "true")
    assert page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y) === document.body",
        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
    )
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(pop).not_to_be_visible()
    expect(rail).to_have_attribute("aria-expanded", "false")


def test_integration_tokens_are_masked_without_login_fields(page):
    register(page, "e2e_token_fields")
    page.evaluate("window.openSettingsCategory('integrations')")
    view = page.locator('#setPop .setView[data-category="integrations"]')
    expect(view.locator("#zoteroApiKey")).to_be_visible()
    expect(view.locator('input[type="password"]')).to_have_count(0)
    expect(view.locator("#gitEmail")).to_have_attribute("autocomplete", "off")
    for selector in ("#gitToken", "#zoteroApiKey"):
        field = view.locator(selector)
        expect(field).to_have_value("")
        expect(field).to_have_attribute("autocomplete", "off")
        field.fill("test-token")
        expect(field).to_have_css("-webkit-text-security", "disc")
        field.locator("..").locator(".vsEye").click()
        expect(field).to_have_css("-webkit-text-security", "none")
        expect(field).to_have_value("test-token")
        field.locator("..").locator(".vsClear").click()
        expect(field).to_have_value("")
        expect(field).to_have_css("-webkit-text-security", "disc")
