"""Small client fixes from the product review: search hint, mention list, share error, compare label, tab name."""
from playwright.sync_api import expect

from e2e.helpers import open_entry, put_source, register, show_panel


def _open_doc(page, name, content="= Intro\n\nSome needletexte here.\n"):
    register(page, name)
    created = page.request.post("/api/docs/create", data={"title": "Alpha doc", "content": content}).json()
    doc = next(d for d in page.request.get("/api/docs").json()["own"] if d["id"] == created["id"])
    page.reload()
    page.wait_for_function("window.__booted === true")
    open_entry(page, "Alpha doc")
    expect(page.locator("#title")).to_have_text("Alpha doc")
    expect(page.locator("#wsTxt")).to_contain_text("Live")
    return doc["id"], doc["project_id"]


def test_empty_search_offers_content_search(page):
    _open_doc(page, "qw_search")
    show_panel(page, "search")
    page.click("#qFilter")  # content search is on by default: turn it off first
    page.locator('#searchFilters [data-sf="content"]').click()
    page.keyboard.press("Escape")
    page.fill("#q", "needletexte")
    expect(page.locator("#searchEmpty")).to_be_visible()
    hint = page.locator("#searchInContent")
    expect(hint).to_be_visible()
    hint.click()
    expect(page.locator("#searchRes .sres", has_text="Alpha doc")).to_be_visible()
    page.fill("#q", "nothing-anywhere")
    expect(page.locator("#searchEmpty")).to_be_visible()
    expect(hint).to_be_hidden()  # content search already on: nothing left to offer


def test_mention_list_is_not_clipped_and_keyboard_picks(page):
    assert page.request.post("/api/register", data={"username": "qw_bob", "password": "pass1234pass"}).ok
    _, pid = _open_doc(page, "qw_alice")
    assert page.request.post(f"/api/projects/{pid}/members", data={"username": "qw_bob", "role": "reviewer"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    open_entry(page, "Alpha doc")
    expect(page.locator("#wsTxt")).to_contain_text("Live")
    page.click("#cm .cm-content")
    page.click("#cNew")
    inp = page.locator("#popNew")
    expect(inp).to_be_focused()
    inp.press_sequentially("hi @qw")
    box = page.locator(".mbox")
    expect(box).to_be_visible()
    assert box.evaluate("""b => {
      const r = b.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
      return r.bottom <= innerHeight && b.contains(hit)
    }""")  # fully on screen, not cut off by the scrolling comment popover
    expect(box.locator("button.on")).to_have_text("@qw_bob")
    inp.press("Enter")
    expect(box).to_have_count(0)
    expect(inp).to_have_value("hi @qw_bob ")  # Enter picked the name instead of sending the comment


def test_share_with_unknown_user_explains_the_failure(page):
    _open_doc(page, "qw_share")
    page.click("#shareBtn")
    page.fill("#sharePop input", "nobody_here")
    page.keyboard.press("Enter")
    expect(page.locator("#toast")).to_contain_text("Could not add this user. Check the username.")


def test_error_list_shows_each_position_once(page):
    _open_doc(page, "qw_errors")
    put_source(page, "= Title\n#let x = (\n")
    expect(page.locator("#eBadge")).to_be_visible(timeout=30_000)
    page.click("#eBadge")
    row = page.locator("#pop .er").first
    expect(row.locator(".ln")).to_contain_text("Line")
    expect(row.locator(".em")).not_to_contain_text("· line")


def test_compare_names_the_version_that_is_also_last_viewed(page):
    _open_doc(page, "qw_compare")
    page.click("#histBtn")
    row = page.locator("#histPop .srow").first
    expect(row).to_be_visible()
    row.locator(".histMore").click()
    page.get_by_role("menuitem", name="Compare").click()
    picked = page.locator(".chgSince option:checked")
    expect(picked).to_contain_text(",")  # day and time of the version, not only "Last viewed"


def test_deleting_a_comment_closes_its_card_instead_of_jumping_to_a_neighbour(page):
    did, _ = _open_doc(page, "qw_comment_delete", "= Title\n\nOne line with first and second words.\n")
    for quote in ("first", "second"):
        assert page.request.post(f"/api/docs/{did}/comments", data={"anchor": 3, "quote": quote, "anchor_quote": quote, "text": f"note {quote}"}).ok
    page.reload()
    page.wait_for_function("window.__booted === true")
    open_entry(page, "Alpha doc")
    expect(page.locator("#wsTxt")).to_contain_text("Live")
    page.locator("[data-comment-id]", has_text="second").click()
    card = page.locator("#pop")
    expect(card.locator(".th .tx")).to_have_text("note second")
    card.locator(".th .hd .acts button.danger").click()
    expect(card).to_be_hidden()
    page.locator("[data-comment-id]", has_text="first").click()
    expect(card.locator(".th .tx")).to_have_text("note first")


def test_reload_reopens_the_document_of_this_tab(page, ctx):
    _open_doc(page, "qw_reload")
    page.reload()
    page.wait_for_function("window.__booted === true")
    expect(page.locator("#title")).to_have_text("Alpha doc")
    expect(page.locator("#welcome")).to_be_hidden()

    other = ctx.new_page()  # a new tab starts on the start page
    other.goto("/")
    other.wait_for_function("window.__booted === true")
    expect(other.locator("#welcome")).to_be_visible()
    other.close()

    tab = page.locator("#tabs .tabw").first  # closing the document: a reload stays on the start page
    tab.hover()
    tab.locator("button.tx").click()
    expect(page.locator("#welcome")).to_be_visible()
    page.reload()
    page.wait_for_function("window.__booted === true")
    page.wait_for_timeout(500)
    expect(page.locator("#welcome")).to_be_visible()
