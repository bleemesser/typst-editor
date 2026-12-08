"""Menu hover: submenus close at once, row actions stay visible but untinted while a menu is open."""
from helpers import create_doc, put_file, register, tree_row
from playwright.sync_api import expect


def _token(page, name):
    return page.evaluate(
        """(name) => {
            const d = document.createElement('div')
            d.style.backgroundColor = `var(${name})`
            d.style.color = `var(${name})`
            document.body.appendChild(d)
            const cs = getComputedStyle(d)
            const out = { bg: cs.backgroundColor, color: cs.color }
            d.remove()
            return out
        }""",
        name,
    )


def test_hovering_another_item_closes_the_submenu_immediately(page):
    register(page, "e2e_submenu_close")
    create_doc(page, "Submenu close")
    row = page.locator("#own .doc").filter(has=page.locator(".t", has_text="Submenu close")).first
    row.hover()
    row.locator("button[data-side-menu]").click()
    menu = page.locator("#menu")
    expect(menu).to_be_visible()
    menu.locator("button").filter(has_text="Copy to").hover()
    expect(page.locator("#submenu")).to_be_visible()

    hidden = page.evaluate(
        """() => {
            const trash = [...document.querySelectorAll('#menu button')]
                .find(b => b.textContent.includes('Move to trash'))
            trash.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'mouse' }))
            return document.querySelector('#submenu').hidden
        }"""
    )
    assert hidden  # no 400 ms leftover panel over the rows below


def test_row_actions_stay_visible_but_not_tinted_while_a_menu_is_open(page):
    register(page, "e2e_row_actions")
    create_doc(page, "Row actions")
    row = tree_row(page, "Row actions.typ")
    row.hover()
    row.locator("button[data-side-menu]").click()
    menu = page.locator("#menu")
    expect(menu).to_be_visible()

    box = menu.bounding_box()
    assert box
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 20)  # the pointer leaves the row
    pid = page.evaluate("() => teNav.navPid()")
    assert put_file(page.request, pid, "refresh.typ", "x").ok
    expect(tree_row(page, "refresh.typ")).to_be_visible()  # the refresh replaced the row under the menu

    hover = _token(page, "--hover")
    active = row.locator('button[data-side-menu][aria-expanded="true"]')
    expect(active).to_be_visible()  # the new row's menu button stays visible
    expect(active).to_have_css("background-color", hover["bg"])  # and keeps the open tint
