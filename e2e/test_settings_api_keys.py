"""API key role is editable in place; the secret survives the switch."""
from helpers import register
from playwright.sync_api import expect


def _open_api_settings(page):
    register(page, "e2e_key_role")
    page.click("#railAv")
    pop = page.locator("#setPop")
    expect(pop).to_be_visible()
    pop.locator('.setNavItem[data-category="api"]').click()
    expect(pop.locator(".keyCreateRow")).to_be_visible()
    page.wait_for_timeout(600)  # key/session fetches re-render the settings view once
    return pop


def test_api_key_role_switch_in_place(page, base_url):
    pop = _open_api_settings(page)
    row = pop.locator(".keyCreateRow")
    row.locator("input").fill("e2e-role")
    role_pick = row.locator('.keyPick[data-setting-field="keyRole"]')
    role_pick.click()
    page.locator("#menu button", has_text="only review").click()
    expect(role_pick).to_have_text("only review")
    row.locator(".keyCreateBtn").click()
    overlay = page.locator("#keySecret")
    expect(overlay).to_be_visible()
    secret = overlay.locator(".keySecretValue").input_value()
    overlay.locator(".keySecretClose").click()
    expect(overlay).to_have_count(0)
    hint = pop.locator("code").last
    expect(hint).to_have_text("tpe_" + secret[4:12] + "...")
    expect(hint).to_have_attribute("title", "tpe_" + secret[4:12] + "…")
    role = pop.locator(".keyRoleSel")
    expect(role).to_have_value("reviewer")
    with page.expect_response(lambda r: r.request.method == "PATCH" and "/api/keys/" in r.url) as resp:
        role.select_option("editor")
    assert resp.value.ok
    expect(role).to_have_value("editor")
    assert page.locator("#keySecret").count() == 0  # no reissue: no new secret overlay
    keys = page.context.request.get(f"{base_url}/api/keys")  # keys are managed by the web session only
    assert keys.ok
    assert next(k for k in keys.json()["keys"] if k["name"] == "e2e-role")["role"] == "editor"


def test_failed_key_creation_keeps_the_webhook(page):
    register(page, "e2e_key_hook")
    page.click("#railAv")
    pop = page.locator("#setPop")
    pop.locator('.setNavItem[data-category="api"]').click()
    expect(pop.locator(".keyCreateRow")).to_be_visible()
    page.wait_for_timeout(600)  # key/session fetches re-render the settings view once
    pop.locator(".keyCreateRow input").fill("hooked")
    pop.locator(".keyHook").fill("http://127.0.0.1/hook")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/keys")) as resp:
        pop.locator(".keyCreateBtn").click()
    assert resp.value.status == 400
    expect(pop.locator(".keyCreateBtn")).to_be_enabled()
    expect(pop.locator(".keyHook")).to_have_value("http://127.0.0.1/hook")


def test_git_email_saves_with_its_button(page, base_url):
    register(page, "e2e_git_mail")
    page.click("#railAv")
    pop = page.locator("#setPop")
    pop.locator('.setNavItem[data-category="integrations"]').click()
    email, save = pop.locator("#gitEmail"), pop.locator(".gitForm > button")
    expect(save).to_be_disabled()
    email.fill("me@example.org")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/me/git-email")) as resp:
        save.click()
    assert resp.value.ok
    expect(save).to_be_disabled()
    assert page.request.get("/api/me").json()["git_email"] == "me@example.org"
