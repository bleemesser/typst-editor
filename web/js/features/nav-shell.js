// Sidebar shell: the rail picks one full-height panel, the project switcher and the project menu.
// Function declarations only for what closeView() reaches during boot.
function navPanes() { return ['files', 'ol', 'search', 'tpl', 'shared', 'trash'] }
function navPane() { return $('side').dataset.pane || 'files' }
function sideOpen() { return !document.body.classList.contains('noside') }
function setSideOpen(open) {
  if (sideOpen() !== open) $('navToggle').click()
}
// show one panel; opts.open expands a collapsed sidebar, opts.focus moves focus into the panel
function showPane(name, opts = {}) {
  if (!navPanes().includes(name)) name = 'files'
  const side = $('side')
  side.dataset.pane = name
  try { localStorage.setItem('typst_pane', name) } catch (e) {}
  for (const node of document.querySelectorAll('#side .paneHead, #nav > .pane')) node.hidden = node.dataset.pane !== name
  for (const b of document.querySelectorAll('.railTabs [role="tab"]')) {
    const on = b.dataset.rail === name
    b.setAttribute('aria-selected', String(on))
    b.tabIndex = on ? 0 : -1
    b.classList.toggle('on', on)
  }
  $('nav').setAttribute('aria-labelledby', 'tab' + name[0].toUpperCase() + name.slice(1))
  if (opts.open) setSideOpen(true)
  if (name === 'files') revealActive({ center: true })
  if (name === 'search' && findQ) paintSidebarSearch()
  if (name === 'ol') paintOutline() // a search query filters the outline only while the search panel shows
  if (opts.focus) setTimeout(() => paneFocus(name), 30)
}
function paneFocus(name) {
  if (name === 'search') { const q = $('q'); q.focus(); q.select(); return }
  if (name === 'files') {
    const row = document.querySelector('#own .trow[tabindex="0"]') || document.querySelector('#own .trow')
    if (row) { row.focus(); return }
  }
  const first = document.querySelector(`#nav > .pane[data-pane="${name}"] [tabindex="0"], #nav > .pane[data-pane="${name}"] button`)
  if (first) first.focus()
}
function railPane(name) { // VS Code style: the active panel's button folds the sidebar, any other opens its panel
  if (sideOpen() && navPane() === name) { setSideOpen(false); return }
  showPane(name, { open: true, focus: true })
}
function paintProjectHead() {
  const p = currentProject(), name = $('projName')
  if (!name) return
  name.textContent = p ? p.title : t('nav.pickProject')
  name.classList.toggle('none', !p)
  document.querySelector('#projSwitch .projIco').textContent = p ? Array.from(p.title.trim())[0]?.toUpperCase() || '' : ''
  $('projSwitch').title = p ? t('nav.switchFrom', { project: p.title }) : t('nav.switchProject')
  $('projMenu').hidden = !p
  const ro = !p || !projectEditable(p)
  for (const id of ['tbNewFile', 'tbNewFolder', 'tbUpload']) $(id).hidden = ro
  $('treeFilter').disabled = !p
}
function projectMenuItems(p) {
  const run = fn => () => Promise.resolve().then(fn).catch(e => toast(e.message))
  const owner = p.role === 'owner', main = navMain(p)
  if (typeof window.projectMenuList === 'function') {
    const watch = typeof openWatchBox === 'function' && { label: t('inbox.watchMenu'), keepOpen: true, run: () => openWatchBox(p, $('projMenu')) }
    return [main && { label: t('nav.openMain'), title: main.path, run: run(() => openEntry(p, main)) }, watch, { sep: true }, ...window.projectMenuList(p)].filter(Boolean)
  }
  const zip = () => { const a = document.createElement('a'); a.href = `/api/projects/${p.id}/export-zip`; a.download = ''; document.body.append(a); a.click(); a.remove() }
  const items = [
    main && { label: t('nav.openMain'), title: main.path, run: run(() => openEntry(p, main)) },
    { label: t('nav.downloadZip'), run: zip },
    main && owner && { label: t('nav.shareProject'), run: run(async () => { await openEntry(p, main); $('shareBtn').click() }) },
    typeof openWatchBox === 'function' && { label: t('inbox.watchMenu'), keepOpen: true, run: () => openWatchBox(p, $('projMenu')) },
    { sep: true },
    owner && { label: t('menu.renameShort'), title: t('projects.rename'), run: run(async () => { await renameProject(p, null); paintProjectHead() }) },
    owner && { label: t('menu.actionTrash'), title: t('projects.moveProjectTrash'), danger: true, run: run(() => deleteProject(p)) },
  ].filter(Boolean)
  while (items.length && items[items.length - 1].sep) items.pop()
  return items
}
function railNewMenu(anchor) {
  const p = currentProject(), run = fn => () => Promise.resolve().then(fn).catch(e => toast(e.message))
  const items = [
    { label: t('docs.newProject'), title: t('docs.pickDocSub'), run: run(newProjectFromMenu) },
    { label: t('docs.pickUp'), title: t('docs.pickUpSub'), run: () => $('docPick').click() },
  ]
  if (p && projectEditable(p)) {
    items.push({ head: p.title },
      { label: t('nav.newFile'), run: run(() => { showPane('files', { open: true }); return window.fileToolbar.newFile(p, selectedFolder()) }) },
      { label: t('nav.newFolder'), run: run(() => { showPane('files', { open: true }); return window.fileToolbar.newFolder(p, selectedFolder()) }) },
      { label: t('nav.upload'), run: run(() => window.fileToolbar.upload(p, selectedFolder())) })
  }
  window.showMenuAt(anchor, items, 'left')
}

// project switcher: recent projects, search, all projects
function closeSwitcher(refocus) {
  const box = document.getElementById('switcher')
  if (!box) return
  box.remove()
  $('projSwitch').setAttribute('aria-expanded', 'false')
  document.removeEventListener('pointerdown', switcherOutside, true)
  if (refocus) $('projSwitch').focus()
}
function switcherOutside(e) {
  const box = document.getElementById('switcher')
  if (box && !box.contains(e.target) && !$('projSwitch').contains(e.target)) closeSwitcher(false)
}
function openSwitcher() {
  if (document.getElementById('switcher')) { closeSwitcher(true); return }
  if (!sideOpen()) setSideOpen(true)
  showPane('files')
  if (window.closeMenu) window.closeMenu(false)
  const box = el('div'); box.id = 'switcher'; box.setAttribute('role', 'dialog'); box.setAttribute('aria-label', t('nav.switchProject'))
  const inp = el('input'); inp.type = 'search'; inp.placeholder = t('nav.swSearchPh'); inp.setAttribute('aria-label', t('nav.swSearchPh'))
  inp.setAttribute('role', 'combobox'); inp.setAttribute('aria-controls', 'swList'); inp.setAttribute('aria-expanded', 'true'); inp.autocomplete = 'off'
  const list = el('div', 'swList'); list.id = 'swList'; list.setAttribute('role', 'listbox')
  const foot = el('div', 'swFoot')
  const all = el('button', 'swLink', t('nav.swAll')); all.type = 'button'
  all.onclick = () => { closeSwitcher(false); goHome() }
  const add = el('button', 'swLink', t('nav.swNew')); add.type = 'button'
  add.onclick = () => { closeSwitcher(false); newProjectFromMenu().catch(e => toast(e.message)) }
  foot.append(add, all)
  box.append(inp, list, foot)
  let pick = 0, shown = [], early = false
  const paint = () => {
    const q = inp.value.trim().toLowerCase()
    const ranked = navProjectsByRecent()
    shown = q ? ranked.filter(p => p.title.toLowerCase().includes(q) || String(p.owner || '').toLowerCase().includes(q)).sort((a, b) => navCmp(a.title, b.title)) : ranked.slice(0, 8)
    pick = Math.max(0, Math.min(pick, shown.length - 1))
    list.replaceChildren()
    if (!q) list.append(el('div', 'swHead', t('nav.swRecent')))
    shown.forEach((p, i) => {
      const row = el('div', 'swRow' + (i === pick ? ' on' : '') + (p.id === navPid() ? ' cur' : ''))
      row.id = 'swOpt' + i; row.setAttribute('role', 'option'); row.setAttribute('aria-selected', String(i === pick))
      const ico = el('span', 'swIco'); ico.innerHTML = treeIcon('project')
      const name = el('span', 'swName'); name.append(treeMark(p.title, q))
      row.append(ico, name)
      if (p.role !== 'owner') row.append(el('span', 'swSub', p.owner || ''))
      row.onmousemove = () => { if (pick !== i) { pick = i; paint() } }
      row.onclick = () => choose(i)
      list.append(row)
    })
    if (!shown.length) list.append(el('div', 'swEmpty', t('nav.swNone')))
    inp.setAttribute('aria-activedescendant', shown.length ? 'swOpt' + pick : '')
    list.querySelector('.swRow.on')?.scrollIntoView({ block: 'nearest' })
  }
  const choose = i => {
    const p = shown[i]
    if (!p) return
    closeSwitcher(false)
    openProject(p.id).then(() => { const row = document.querySelector('#own .trow[tabindex="0"]'); if (row && !docId) row.focus() }).catch(e => toast(e.message))
  }
  inp.oninput = () => { pick = 0; paint() }
  inp.onkeydown = e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); pick = Math.min(shown.length - 1, pick + 1); paint() }
    else if (e.key === 'ArrowUp') { e.preventDefault(); pick = Math.max(0, pick - 1); paint() }
    else if (e.key === 'Enter') { e.preventDefault(); if (shown.length) choose(pick); else early = !navState().listed }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeSwitcher(true) }
  }
  box.onkeydown = e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeSwitcher(true) } }
  box.repaint = () => { paint(); if (early && navState().listed) { early = false; choose(pick) } } // Enter came before the project list
  document.body.append(box)
  const r = $('projSwitch').getBoundingClientRect()
  box.style.left = Math.round(r.left) + 'px'
  box.style.top = Math.round(r.bottom + 4) + 'px'
  box.style.width = Math.round(Math.max(r.width + 34, 260)) + 'px'
  $('projSwitch').setAttribute('aria-expanded', 'true')
  paint()
  inp.focus() // at once: keys typed right after the click must reach the search box
  setTimeout(() => document.addEventListener('pointerdown', switcherOutside, true))
}
function wireNavShell() {
  const side = $('side')
  if (side.dataset.wired) return
  side.dataset.wired = '1'
  wireTree()
  const rail = { files: 'files', ol: 'ol', search: 'search', tpl: 'tpl', shared: 'shared', trash: 'trash' }
  for (const b of document.querySelectorAll('.railTabs [role="tab"]')) b.addEventListener('click', () => railPane(rail[b.dataset.rail]))
  document.querySelector('.railTabs').addEventListener('keydown', e => { // arrows walk the rail tabs
    const tabs = [...document.querySelectorAll('.railTabs [role="tab"]')], i = tabs.indexOf(document.activeElement)
    if (i < 0) return
    const to = e.key === 'ArrowDown' ? i + 1 : e.key === 'ArrowUp' ? i - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? tabs.length - 1 : null
    if (to == null) return
    e.preventDefault()
    tabs[(to + tabs.length) % tabs.length].focus()
  })
  $('new').onclick = e => { e.stopPropagation(); railNewMenu($('new')) }
  $('projSwitch').onclick = e => { e.stopPropagation(); openSwitcher() }
  addEventListener('te:project', () => document.getElementById('switcher')?.repaint())
  $('projSwitch').onkeydown = e => { if (e.key === 'ArrowDown') { e.preventDefault(); openSwitcher() } }
  $('projMenu').onclick = e => {
    e.stopPropagation()
    const p = currentProject()
    if (p) window.showMenuAt($('projMenu'), projectMenuItems(p), 'left')
  }
  $('navToggle').addEventListener('click', paintRailState)
  document.querySelectorAll('[data-rail="toggle"]').forEach(b => b.addEventListener('click', () => setTimeout(paintRailState)))
  let saved = 'files'
  try { saved = localStorage.getItem('typst_pane') || 'files' } catch (e) {}
  showPane(navPanes().includes(saved) ? saved : 'files')
  try { // below 1200 px the sidebar starts folded to the rail, unless the user opened it here before
    const pref = localStorage.getItem('typst_side_open')
    if (innerWidth > 720 && (pref === '0' || (pref == null && innerWidth < 1200)) && sideOpen()) $('navToggle').click()
  } catch (e) {}
  $('navToggle').addEventListener('click', () => { if (innerWidth > 720) lsSet('typst_side_open', sideOpen() ? '1' : '0') })
  paintRailState()
  paintProjectHead()
}
function paintRailState() {
  const open = sideOpen()
  document.querySelectorAll('.sbRail .mark').forEach(b => {
    const label = t(open ? 'shell.sbCollapse' : 'shell.railToggle')
    b.title = label; b.setAttribute('aria-label', label); b.setAttribute('aria-expanded', String(open))
  })
}
wireNavShell()
window.teNav = { currentProject, navPid, navEntry, openEntry, openProject, openProjectOnly, refreshProject, revealActive, selectedFolder, crumbs }
