// The Files panel: one project as a tree (folders first, A-Z), type icons, main and preview badges, a filter and keyboard navigation.
// Function declarations only: closeView() paints the tree during boot, before later files' top level has run.
function treeIcon(name) {
  const p = {
    folder: '<path d="M2 4.4c0-.6.4-1 1-1h3.1l1.4 1.6H13c.6 0 1 .4 1 1v6.2c0 .6-.4 1-1 1H3c-.6 0-1-.4-1-1z"/>',
    folderOpen: '<path d="M2 12V4.4c0-.6.4-1 1-1h3.1l1.4 1.6H12c.6 0 1 .4 1 1v1"/><path d="M2 12l1.5-4.3c.2-.5.5-.7 1-.7h9.2c.5 0 .8.5.7 1l-1.3 3.7c-.2.5-.5.6-1 .6H2.9c-.5 0-.9-.2-.9-.3z"/>',
    typ: '<path d="M4 1.8h5.2L12.5 5v9.2H4z"/><path d="M9 1.8V5h3.5"/><path d="M6.2 7.8h3.6M8 7.8V12"/>',
    image: '<rect x="2.2" y="3" width="11.6" height="10" rx="1.6"/><circle cx="5.8" cy="6.4" r="1.1"/><path d="M13.8 10.6l-3.2-3.1-5.7 5.5"/>',
    bib: '<path d="M3.5 3.2c0-.4.3-.7.7-.7H12v9.2H4.6c-.6 0-1.1.5-1.1 1.1z"/><path d="M3.5 12.8c0 .6.5 1 1.1 1H12v-2.1"/><path d="M6.3 5.3h3.4"/>',
    data: '<rect x="2.5" y="2.8" width="11" height="10.4" rx="1.4"/><path d="M2.5 6.3h11M2.5 9.7h11M6.2 6.3v6.9"/>',
    font: '<path d="M3.6 13L7.2 3h1.6l3.6 10"/><path d="M5 9.2h6"/>',
    pdf: '<path d="M4 1.8h5.2L12.5 5v9.2H4z"/><path d="M9 1.8V5h3.5"/><path d="M6.2 8.6h3.6M6.2 11h2.4"/>',
    file: '<path d="M4 1.8h5.2L12.5 5v9.2H4z"/><path d="M9 1.8V5h3.5"/>',
    chev: '<path d="M6 4l4 4-4 4"/>',
    house: '<path d="M2.6 7.6L8 3l5.4 4.6"/><path d="M4.2 6.6V13h7.6V6.6"/>',
    eye: '<path d="M1.7 8s2.3-4.2 6.3-4.2S14.3 8 14.3 8s-2.3 4.2-6.3 4.2S1.7 8 1.7 8Z"/><circle cx="8" cy="8" r="1.8"/>',
    snippet: '<path d="M5.5 3.5c-1.5 0-2 .6-2 1.8v1.4c0 .8-.5 1.3-1.3 1.3.8 0 1.3.5 1.3 1.3v1.4c0 1.2.5 1.8 2 1.8M10.5 3.5c1.5 0 2 .6 2 1.8v1.4c0 .8.5 1.3 1.3 1.3-.8 0-1.3.5-1.3 1.3v1.4c0 1.2-.5 1.8-2 1.8"/>',
    project: '<rect x="2.2" y="2.2" width="11.6" height="11.6" rx="2.4"/><path d="M5.2 6h5.6M5.2 8.5h5.6M5.2 11h3.2"/>',
  }[name] || ''
  return `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${p}</svg>`
}
function treeKind(path) {
  const ext = (String(path).match(/\.([^./]+)$/) || [])[1]?.toLowerCase() || ''
  if (ext === 'typ') return 'typ'
  if (/^(png|jpe?g|gif|svg|webp|bmp)$/.test(ext)) return 'image'
  if (/^(bib|csl)$/.test(ext)) return 'bib'
  if (/^(csv|tsv|json|ya?ml|toml|xml|txt)$/.test(ext)) return 'data'
  if (/^(ttf|otf|woff2?|ttc)$/.test(ext)) return 'font'
  if (ext === 'pdf') return 'pdf'
  return 'file'
}
function treeFilterQ() { const box = document.getElementById('treeFilter'); return box ? box.value.trim().toLowerCase() : '' }
function treeMark(text, q) { // label text with the filter match marked, DOM-built
  const frag = document.createDocumentFragment(), s = String(text)
  const at = q ? s.toLowerCase().indexOf(q) : -1
  if (at < 0 || s.toLowerCase().length !== s.length) { frag.append(s); return frag }
  frag.append(s.slice(0, at), el('mark', 'qhit', s.slice(at, at + q.length)), s.slice(at + q.length))
  return frag
}
function treeRow(path) {
  return [...document.querySelectorAll('#own .trow')].find(r => r.dataset.path === path) || null
}
function treeRows() { return [...document.querySelectorAll('#own .trow')] }
function focusTreeRow(path) {
  const row = treeRow(path)
  if (!row) return
  treeRoving(row)
  try { row.focus({ preventScroll: true }); row.scrollIntoView({ block: 'nearest' }) } catch (e) {}
}
function treeRoving(row) {
  for (const r of treeRows()) r.tabIndex = r === row ? 0 : -1
}
function treeShut(p, path) { return shut.has('folder:' + p.id + ':' + path) }
function treeToggle(p, path, open) {
  const key = 'folder:' + p.id + ':' + path
  const now = open === undefined ? shut.has(key) : open
  if (now) shut.delete(key); else shut.add(key)
  saveShut(); paintOwn(); focusTreeRow(path)
}
function treeMenuButton(row, items) {
  const more = icoBtn('mini', ICO_MORE)
  more.classList.add('rowMore')
  more.title = t('shell.menuMore'); more.setAttribute('aria-label', more.title)
  more.setAttribute('aria-haspopup', 'menu'); more.setAttribute('aria-expanded', 'false')
  more.tabIndex = -1
  more.dataset.sideMenu = ''
  more.sideMenuItems = () => {
    if (typeof sideSelHolds === 'function' && sideSelHolds(row)) return sideSelMenuItems()
    const s = window.changeSession
    const staged = s && s.project === navPid() ? s.files.get(row.dataset.packageKey) : null
    if (staged?.action === 'delete') return [{ label: t('packages.discardFile'), danger: true, run: () => discardSessionFile(staged).catch(e => toast(e.message)) }]
    return items()
  }
  row.appendChild(more)
  return more
}
function treeEntryItems(p, e) {
  return e.kind === 'folder' ? window.folderMenuList(p, e.path) : window.fileMenuList(p, e)
}
function treeRowMenu(row, anchor) {
  const items = row.querySelector('[data-side-menu]')?.sideMenuItems?.() || []
  if (items.length) window.showMenuAt(anchor, items)
}
// one row: twisty, type icon, name, badges and the row menu
function treeEntryRow(ctx, e, depth) {
  const { p, q, main } = ctx, folder = e.kind === 'folder', name = navBase(e.path)
  const row = el('div', 'trow')
  row.classList.add(...(folder ? ['fhd', 'folder'] : ['doc', 'sub']))
  row.setAttribute('role', 'treeitem')
  row.setAttribute('aria-level', String(depth + 1))
  row.dataset.path = e.path
  row.dataset.kind = folder ? 'folder' : 'file'
  row.title = e.path
  row.tabIndex = -1
  row.style.setProperty('--lv', depth)
  const tw = el('span', 'tw'); tw.setAttribute('aria-hidden', 'true')
  const ico = el('span', 'ti ti-' + (folder ? 'folder' : treeKind(e.path)))
  if (folder) {
    const open = q ? true : !treeShut(p, e.path)
    row.setAttribute('aria-expanded', String(open))
    row.dataset.folderPath = e.path
    tw.innerHTML = treeIcon('chev')
    ico.innerHTML = treeIcon(open ? 'folderOpen' : 'folder')
    const label = el('b', 't'); label.append(treeMark(name, q))
    row.append(tw, ico, label)
  } else {
    if (e.doc_id) { row.dataset.docId = e.doc_id; row.dataset.packageKey = ['document', e.doc_id, ''].join(':') }
    else row.dataset.packageKey = ['file', '', e.path].join(':')
    ico.innerHTML = treeIcon(treeKind(e.path))
    const label = el('span', 't'), dot = name.lastIndexOf('.')
    if (dot > 0) { label.append(treeMark(name.slice(0, dot), q)); label.append(el('span', 'ext', name.slice(dot))) }
    else label.append(treeMark(name, q))
    row.append(tw, ico, label)
    if (e.doc_id) {
      const isMain = main && main.doc_id === e.doc_id
      const badge = el('span', 'tb ' + (isMain ? 'tbMain' : 'tbEye'))
      badge.innerHTML = treeIcon(isMain ? 'house' : 'eye')
      badge.title = t(isMain ? 'nav.mainBadge' : 'nav.eyeBadge')
      badge.setAttribute('role', 'img'); badge.setAttribute('aria-label', badge.title)
      row.appendChild(badge)
    }
    if (e.zotero) treeZoteroBadge(row, p, e)
  }
  treeMenuButton(row, () => treeEntryItems(p, e))
  window.treeDrag(row, p, e)
  window.treeDropTarget(row, p, folder ? e.path : navDir(e.path))
  return row
}
function treeZoteroBadge(row, p, e) {
  const spinning = !!window.isZoteroSyncing?.(p.id, e.path), canSync = projectEditable(p) && !window.changeSession
  const badge = el('button', 'zoteroBadge' + (e.zotero.last_error ? ' warn' : '') + (spinning ? ' spinning' : ''))
  badge.type = 'button'; badge.dataset.zoteroSync = p.id + ':' + e.path; badge.innerHTML = svgI(TOOL_ICONS.sync); badge.disabled = !canSync
  badge.tabIndex = -1
  badge.title = (canSync ? t('zotero.syncNow') + ' · ' : '') + (window.zoteroLinkTitle?.(e.zotero) || ''); badge.setAttribute('aria-label', badge.title)
  badge.onclick = async ev => { ev.stopPropagation(); badge.classList.add('spinning'); try { await window.syncZoteroFile?.(p.id, e.path) } finally { badge.classList.remove('spinning') } }
  row.appendChild(badge)
}
function paintTree() {
  const box = $('own')
  const focused = document.activeElement
  const held = focused && box.contains(focused) ? focused.closest('.trow')?.dataset.path : null
  const heldMenu = !!held && focused.matches('[data-side-menu]')
  const scroll = $('nav').scrollTop
  box.replaceChildren()
  const p = currentProject()
  if (!p) {
    box.removeAttribute('role')
    const empty = el('div', 'paneEmpty')
    empty.append(el('p', null, t(projects.length ? 'nav.pickLead' : 'nav.noProjects')))
    const b = el('button', 'paneCta', t(projects.length ? 'nav.pickProject' : 'nav.newProject')); b.type = 'button'
    b.onclick = () => projects.length ? openSwitcher() : newProjectFromMenu()
    empty.append(b)
    box.append(empty)
    return
  }
  const q = treeFilterQ(), entries = navEntries(p), folders = navFolders(p), main = navMain(p), active = navActivePath()
  const group = el('div', 'project-group')
  group.dataset.projectId = p.id
  group.setAttribute('role', 'tree')
  group.setAttribute('aria-label', t('nav.treeLabel', { project: p.title }))
  const head = el('div', 'fhd project treeRoot'), hb = document.createElement('b'); hb.textContent = p.title
  head.append(hb)
  group.append(head)
  const ctx = { p, q, main }
  const kids = new Map()
  const kid = dir => { if (!kids.has(dir)) kids.set(dir, { folders: [], files: [] }); return kids.get(dir) }
  for (const f of folders) kid(navDir(f)).folders.push({ kind: 'folder', path: f })
  for (const e of entries) kid(navDir(e.path)).files.push(e)
  let keep = null
  if (q) { // filter: matching entries and folders plus every folder above them
    keep = new Set()
    const up = path => { for (let d = navDir(path); d; d = navDir(d)) keep.add(d) }
    const hitDirs = [...folders].filter(f => navBase(f).toLowerCase().includes(q))
    const inHit = path => hitDirs.some(f => path.startsWith(f + '/'))
    for (const e of entries) if (navBase(e.path).toLowerCase().includes(q) || inHit(e.path)) { keep.add(e.path); up(e.path) }
    for (const f of folders) if (hitDirs.includes(f) || inHit(f)) { keep.add(f); up(f) }
  }
  let n = 0
  const walk = (dir, depth) => {
    const k = kids.get(dir)
    if (!k) return
    const byName = (a, b) => navCmp(navBase(a.path), navBase(b.path))
    for (const f of k.folders.sort(byName)) {
      if (keep && !keep.has(f.path)) continue
      group.append(treeEntryRow(ctx, f, depth)); n++
      if (q || !treeShut(p, f.path)) {
        const before = group.childElementCount
        walk(f.path, depth + 1)
        if (!q && group.childElementCount === before) {
          const hint = el('div', 'folderEmpty', t('docs.folderEmpty'))
          hint.style.setProperty('--lv', depth + 1)
          window.treeDropTarget(hint, p, f.path)
          group.append(hint)
        }
      }
    }
    for (const e of k.files.sort(byName)) {
      if (keep && !keep.has(e.path)) continue
      const row = treeEntryRow(ctx, e, depth)
      if (e.path === active) { row.classList.add('cur'); row.setAttribute('aria-current', 'true') }
      group.append(row); n++
    }
  }
  walk('', 0)
  if (!n) {
    const empty = el('div', 'paneEmpty')
    empty.append(el('p', null, q ? t('nav.noMatch', { q: treeFilterQ() }) : t('nav.emptyProject')))
    group.append(empty)
  }
  for (const r of group.querySelectorAll('.trow')) r.setAttribute('aria-selected', String(r.dataset.path === active))
  window.treeDropTarget(group, p, '')
  box.append(group)
  const focusRow = (held && treeRow(held)) || treeRow(active) || treeRow(navState().selPath) || group.querySelector('.trow')
  if (focusRow) treeRoving(focusRow)
  if (held && focusRow && focusRow.dataset.path === held) {
    const target = heldMenu ? focusRow.querySelector('[data-side-menu]') : focusRow
    if (heldMenu) focusRow.classList.add('menu-open') // the row action is hidden until its row is hovered or open
    try { target.focus({ preventScroll: true }) } catch (e) {}
    if (heldMenu) focusRow.classList.remove('menu-open')
  }
  $('nav').scrollTop = scroll
  if (box.querySelector('.sel') && typeof paintSideSel === 'function') paintSideSel()
}
function treeEntryFor(row) {
  const p = currentProject()
  if (!p || !row) return null
  if (row.dataset.kind === 'folder') return { p, e: { kind: 'folder', path: row.dataset.path } }
  const e = navEntry(p, row.dataset.path)
  return e ? { p, e } : null
}
function treeActivate(row, opts = {}) {
  const hit = treeEntryFor(row)
  if (!hit) return
  navState().selPath = hit.e.path
  if (hit.e.kind === 'folder') { treeToggle(hit.p, hit.e.path); return }
  openEntry(hit.p, hit.e, opts).catch(err => toast(err.message))
}
function treeTypeahead(ch, from) {
  const s = navState(), now = Date.now()
  s.ta = (now - (s.taAt || 0) < 700 ? s.ta || '' : '') + ch.toLowerCase(); s.taAt = now
  const rows = treeRows(), start = rows.indexOf(from)
  const order = [...rows.slice(start + (s.ta.length > 1 ? 0 : 1)), ...rows.slice(0, start + 1)]
  return order.find(r => navBase(r.dataset.path).toLowerCase().startsWith(s.ta)) || null
}
function treeKeydown(ev) {
  if (ev.defaultPrevented) return
  const row = ev.target.closest && ev.target.closest('#own .trow')
  if (!row || ev.target !== row || ev.altKey || ev.isComposing) return
  const rows = treeRows(), i = rows.indexOf(row), mod = ev.ctrlKey || ev.metaKey
  const go = next => {
    if (!next) return
    ev.preventDefault()
    treeRoving(next); next.focus(); next.scrollIntoView({ block: 'nearest' })
    navState().selPath = next.dataset.path
    if (ev.shiftKey && typeof sideSelRange === 'function' && next.dataset.selKey) sideSelRange(next, mod, row)
    else if (!mod && typeof sideSelPlain === 'function') sideSelPlain(next.dataset.selKey)
  }
  const hit = treeEntryFor(row)
  if (ev.key === 'ArrowDown') { if (rows[i + 1]) go(rows[i + 1]); else ev.preventDefault() }
  else if (ev.key === 'ArrowUp') { if (rows[i - 1]) go(rows[i - 1]); else ev.preventDefault() }
  else if (ev.key === 'Home' && !mod) go(rows[0])
  else if (ev.key === 'End' && !mod) go(rows[rows.length - 1])
  else if (ev.key === 'ArrowRight' && !mod) {
    ev.preventDefault()
    if (row.dataset.kind !== 'folder') return
    if (row.getAttribute('aria-expanded') === 'false') treeToggle(hit.p, row.dataset.path, true)
    else if (rows[i + 1] && rows[i + 1].dataset.path.startsWith(row.dataset.path + '/')) go(rows[i + 1])
  } else if (ev.key === 'ArrowLeft' && !mod) {
    ev.preventDefault()
    if (row.dataset.kind === 'folder' && row.getAttribute('aria-expanded') === 'true') treeToggle(hit.p, row.dataset.path, false)
    else { const up = navDir(row.dataset.path); if (up) go(treeRow(up)) }
  } else if ((ev.key === 'Enter' || ev.key === ' ') && !mod && !ev.shiftKey) {
    ev.preventDefault(); treeActivate(row)
  } else if (ev.key === 'ContextMenu' || (ev.key === 'F10' && ev.shiftKey)) {
    ev.preventDefault(); treeRowMenu(row, row.querySelector('.rowMore') || row)
  } else if (ev.key.length === 1 && !mod && !ev.shiftKey && /\S/.test(ev.key)) {
    const next = treeTypeahead(ev.key, row)
    if (next) go(next)
  }
}
function treeClick(ev) {
  if (ev.target.closest('button,input')) return
  const row = ev.target.closest('#own .trow')
  if (!row) return
  treeRoving(row)
  if (ev.detail > 1) return
  treeActivate(row)
}
function treeContext(ev) {
  if (ev.target.closest('.trow,input')) return
  const p = currentProject()
  if (!p || !projectEditable(p)) return
  ev.preventDefault()
  window.emptyAreaMenu(p, '', treeCtxAnchor(ev.clientX, ev.clientY))
}
function treeCtxAnchor(x, y) { // a point-sized anchor so the shared menu opens at the pointer
  let a = document.getElementById('treeCtxAnchor')
  if (!a) { a = el('span'); a.id = 'treeCtxAnchor'; a.setAttribute('aria-hidden', 'true'); document.body.append(a) }
  a.style.left = x + 'px'; a.style.top = y + 'px'
  return a
}
function wireTree() {
  const box = $('own')
  if (box.dataset.wired) return
  box.dataset.wired = '1'
  box.addEventListener('keydown', treeKeydown)
  box.addEventListener('click', treeClick)
  box.addEventListener('contextmenu', treeContext)
  box.addEventListener('focusin', ev => { const row = ev.target.closest && ev.target.closest('.trow'); if (row) { treeRoving(row); navState().selPath = row.dataset.path } })
  const f = $('treeFilter')
  f.addEventListener('input', () => { $('treeFilterClear').hidden = !f.value; paintOwn() })
  f.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' && f.value) { ev.preventDefault(); ev.stopPropagation(); f.value = ''; $('treeFilterClear').hidden = true; paintOwn() }
    else if (ev.key === 'ArrowDown') { const first = treeRows()[0]; if (first) { ev.preventDefault(); treeRoving(first); first.focus() } }
    else if (ev.key === 'Enter') { const first = treeRows().find(r => r.dataset.kind === 'file'); if (first) { ev.preventDefault(); treeActivate(first, { focusTree: true }) } }
  })
  $('treeFilterClear').onclick = () => { f.value = ''; $('treeFilterClear').hidden = true; paintOwn(); f.focus() }
  const withProject = fn => () => { const p = currentProject(); if (p) Promise.resolve().then(() => fn(p)).catch(err => toast(err.message)) }
  $('tbNewFile').onclick = withProject(p => window.fileToolbar.newFile(p, selectedFolder()))
  $('tbNewFolder').onclick = withProject(p => window.fileToolbar.newFolder(p, selectedFolder()))
  $('tbUpload').onclick = withProject(p => window.fileToolbar.upload(p, selectedFolder()))
}
