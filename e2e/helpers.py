"""Shared selectors/flows for the browser smoke tests (ids come from web/index.shell.html)."""
from playwright.sync_api import Page, expect
from playwright.sync_api import TimeoutError as PwTimeout


def _goto_home(page: Page) -> None:
    # Ein Retry nur bei Navigation-Timeout: CI-Runner stallsen gelegentlich
    # beim Kaltaufbau frischer Kontexte (15s), lokal + App-seitig unauffällig.
    try:
        page.goto("/")
    except PwTimeout:
        page.goto("/")
    page.wait_for_function("window.__booted === true")


def _check_name(name: str) -> None:
    assert len(name) <= 20, f"test username {name!r} has {len(name)} chars, the backend allows 20"


def register(page: Page, name: str, pw: str = "pass1234pass", *, via_ui: bool = False) -> None:
    _check_name(name)
    if via_ui:
        _goto_home(page)
        page.click("#mode")  # switch "Sign in" -> "Sign up"
        page.fill("#u", name)
        page.fill("#p", pw)
        page.click("#go")
    else:
        response = page.request.post("/api/register", data={"username": name, "password": pw})
        assert response.ok, response.text()
        _goto_home(page)
    expect(page.locator("#app")).to_be_visible()


def login(page: Page, name: str, pw: str = "pass1234pass") -> None:
    _check_name(name)
    _goto_home(page)
    page.fill("#u", name)
    page.fill("#p", pw)
    page.click("#go")
    expect(page.locator("#app")).to_be_visible()


def create_doc(page: Page, title: str = "New document") -> None:
    page.click("#new")
    page.locator("#menu button").first.click()  # "Project" entry of the + menu
    expect(page.locator("#mHead")).to_have_text("New project")
    page.fill("#mInp", title)
    page.click("#mYes")
    expect(page.locator("#title")).to_have_text(title)
    expect(page.locator("#cm .cm-content")).to_be_visible()
    expect(page.locator("#cm .cm-content")).to_have_attribute("contenteditable", "true")


def wait_doc_sync(page: Page, timeout: int = 15_000) -> None:
    """Wait for the first live sync before typing into a document.

    The editor stays read-only until the server text arrives over the
    WebSocket. Offline tests skip the wait: nothing will arrive there.
    """
    if page.evaluate("() => navigator.onLine === false"):
        return
    try:
        page.wait_for_function("window.__docSynced === true", timeout=timeout)
    except PwTimeout:
        pass  # no live document (or the socket never came up): keep the test's own assertions


def type_source(page: Page, text: str) -> None:
    wait_doc_sync(page)
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+A")
    # Keyboard.type drops single keys when the CI runner is loaded; execCommand
    # replaces the selection through the same CodeMirror input path as typing.
    assert page.evaluate("(t) => document.execCommand('insertText', false, t)", text)


def put_source(page: Page, text: str) -> None:
    """Replace the whole source in one edit once the live connection stands.

    The fixtures of the sync tests are measured against the exact source, so
    they insert it in one edit and not key by key.
    """
    wait_doc_sync(page)
    page.click("#cm .cm-content")
    page.keyboard.press("ControlOrMeta+A")
    assert page.evaluate("(t) => document.execCommand('insertText', false, t)", text)


def open_private_copy(page: Page, name: str) -> None:
    source = page.locator('#cm .cm-content').inner_text()
    response = page.request.post('/api/templates', data={'name': name, 'content': source})
    assert response.ok, response.text()
    show_panel(page, "tpl")
    row = page.locator('#tpls .doc').filter(has_text=name)
    expect(row).to_have_count(1)
    row.locator('.t').click()
    expect(page.locator('#title')).to_have_text(name)


def show_panel(page: Page, name: str) -> None:
    """Open a sidebar panel (files, ol, search, tpl, shared, trash) through its rail tab."""
    tab = page.locator(f'.railTabs [data-rail="{name}"]')
    shown = tab.get_attribute("aria-selected") == "true" and not page.evaluate("document.body.classList.contains('noside')")
    if not shown:
        tab.click()
    expect(page.locator(f'#nav > .pane[data-pane="{name}"]')).to_be_visible()


def tree_row(page: Page, path: str):
    """Return the Files panel row of a project path (file or folder)."""
    show_panel(page, "files")
    return page.locator(f'#own .trow[data-path="{path}"]')


def open_entry(page: Page, name: str) -> None:
    """Open a file or document by name through quick open (any project). A name without an extension is a document."""
    import re
    base = name.split("/")[-1]
    if "." not in base:
        base += ".typ"
    page.wait_for_function("() => window.teNav && window.teNav.currentProject() !== null")  # the project list has arrived
    page.keyboard.press("ControlOrMeta+p")
    box = page.locator("#quickOpen")
    box.locator("input").fill(base)
    box.locator(".qoRow").filter(has=page.locator(".qoName", has_text=re.compile("^" + re.escape(base) + "$"))).first.click()
    expect(box).to_have_count(0)


def put_file(request, project: str, path: str, data, version: str = ""):
    """Create a project file (or overwrite it with its current version) through the raw PUT route."""
    body = data.encode() if isinstance(data, str) else data
    return request.put(f"/api/projects/{project}/files/{path}" + (f"?version={version}" if version else ""), data=body)


def file_paths(request, project: str) -> list[str]:
    return [f["path"] for f in request.get(f"/api/projects/{project}/files").json()["files"]]


def file_text(request, project: str, path: str) -> str:
    response = request.get(f"/api/projects/{project}/files/{path}")
    assert response.ok, response.text()
    return response.text()


def doc_project(request, doc_id: str) -> str:
    return request.get(f"/api/docs/{doc_id}").json()["project_id"]


def docs_in(payload) -> list[dict]:
    """List the documents of a project payload as {id, title, folder}."""
    import posixpath
    return [{"id": e["doc_id"], "title": posixpath.basename(e["path"])[:-4], "folder": posixpath.dirname(e["path"])}
            for e in payload["entries"] if e.get("doc_id")]


def files_in(payload) -> list[dict]:
    """List the plain files of a project payload."""
    return [e for e in payload["entries"] if not e.get("doc_id")]
