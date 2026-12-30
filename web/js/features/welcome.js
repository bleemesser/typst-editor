// Home page while no file is open: quick actions, unread notifications and every project in a sortable table.
// A project with no main document shows its own landing page here instead.
// Only function declarations: closeView() paints it during boot, before later files' top level has run.
function welcomeOn() { return document.body.classList.contains('welcome') }
function setWelcome(on) {
  if (welcomeOn() === on) { if (on) paintWelcome(); return }
  document.body.classList.toggle('welcome', on)
  $('welcome').hidden = !on
  if (on) paintWelcome()
}
function welcomeIcon(path, size = 15) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`
}
function wIco(name) { // a function, not a table: closeView() paints during boot, before a const here would exist
  return {
  new: '<path d="M8 3.5v9M3.5 8h9"/>',
  upload: '<path d="M8 10.5V2.5"/><path d="M4.8 5.5L8 2.3l3.2 3.2"/><path d="M2.5 10v2.3c0 .8.7 1.5 1.5 1.5h8c.8 0 1.5-.7 1.5-1.5V10"/>',
  book: '<path d="M2 3.5c2-.8 4-.8 6 .6 2-1.4 4-1.4 6-.6v9c-2-.8-4-.8-6 .6-2-1.4-4-1.4-6-.6z"/><path d="M8 4.1v9"/>',
  bell: '<path d="M8 2.2a4 4 0 0 0-4 4c0 3-1.5 4.3-1.5 4.3h11S12 9.2 12 6.2a4 4 0 0 0-4-4z"/><path d="M6.5 13a1.5 1.5 0 0 0 3 0"/>',
  sort: '<path d="M5 6.5L8 3.5l3 3M5 9.5l3 3 3-3"/>',
  up: '<path d="M5 9.5L8 6.5l3 3"/>',
  down: '<path d="M5 6.5l3 3 3-3"/>',
  proposal: '<path d="M3 3h10v10H3zM5 6h6M5 9h3"/>',
  }[name]
}
function welcomeButton(label, icon, run, cls) {
  const b = el('button', cls); b.type = 'button'
  const ic = el('span', 'wIco'); ic.innerHTML = welcomeIcon(wIco(icon))
  b.append(ic, el('span', 'wLbl', label))
  b.onclick = () => Promise.resolve().then(run).catch(e => toast(e.message))
  return b
}
function welcomeRow(icon, title, sub, when, open) { // one line: icon, title, muted place, time, arrow on hover
  const row = el('button', 'wRow'); row.type = 'button'
  const ic = el('span', 'wIco'); ic.innerHTML = icon
  const main = el('span', 'wRowMain'); main.append(el('span', 'wRowTitle', title))
  if (sub) main.append(el('span', 'wRowSub', sub))
  const go = el('span', 'wGo'); go.innerHTML = welcomeIcon('<path d="M6 3.5L10.5 8 6 12.5"/>', 12)
  row.append(ic, main, el('span', 'wRowWhen', when), go)
  row.onclick = () => Promise.resolve().then(open).catch(e => toast(e.message))
  return row
}
function welcomeCard(id, title, rows, more) {
  const card = el('section', 'wCard'); card.setAttribute('aria-labelledby', id)
  const head = el('div', 'wCardHeadRow')
  const h = el('h2', 'wCardHead', title); h.id = id
  head.append(h)
  if (more) head.append(more)
  card.append(head, ...rows)
  return card
}
function welcomeInboxCard() { // up to three unread notifications, each opens its place; null when nothing is unread
  let items = []
  try { items = inboxItems.filter(it => !it.is_read).slice(0, 3) } catch (e) {} // boot: inbox.js has not run yet
  if (!items.length) return null
  const all = el('button', 'wMore', t('docs.wInboxAll')); all.type = 'button'
  all.onclick = e => { e.stopPropagation(); $('inboxBtn').click() }
  const rows = items.map(it => welcomeRow(it.type === 'mention' ? '<b class="wAt">@</b>' : welcomeIcon(wIco('bell'), 14),
    inboxText(it), inboxSub(it), ago(it.created_at), () => goInbox(it)))
  return welcomeCard('wInboxH', t('docs.wForYou'), rows, all)
}
function welcomeKeys(e) { // arrows walk the table rows like a list
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
  const rows = [...$('welcome').querySelectorAll('.wRow, .wProj')], i = rows.indexOf(document.activeElement)
  if (i < 0) return
  e.preventDefault()
  rows[Math.max(0, Math.min(rows.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))].focus()
}
function homeState() {
  if (!window.__homeState) window.__homeState = { q: '', sort: 'modified', dir: -1 }
  return window.__homeState
}
function homeRows() {
  const s = homeState(), q = s.q.trim().toLowerCase()
  const rows = projects.map(p => ({ p, at: navProjectTime(p), n: navEntries(p).length, owner: p.role === 'owner' ? '' : p.owner || '' }))
    .filter(r => !q || r.p.title.toLowerCase().includes(q) || r.owner.toLowerCase().includes(q))
  const by = {
    name: (a, b) => navCmp(a.p.title, b.p.title),
    owner: (a, b) => navCmp(a.owner || user, b.owner || user) || navCmp(a.p.title, b.p.title),
    modified: (a, b) => a.at.localeCompare(b.at) || navCmp(b.p.title, a.p.title),
    files: (a, b) => a.n - b.n || navCmp(b.p.title, a.p.title),
  }[s.sort]
  return rows.sort((a, b) => by(a, b) * s.dir)
}
function homeTable() {
  const s = homeState()
  const card = el('section', 'wCard wProjects'); card.setAttribute('aria-labelledby', 'wProjH')
  const head = el('div', 'wCardHeadRow')
  const h = el('h2', 'wCardHead', t('nav.homeProjects')); h.id = 'wProjH'
  const find = el('input', 'wFind'); find.type = 'search'; find.placeholder = t('nav.homeSearchPh'); find.setAttribute('aria-label', t('nav.homeSearchPh'))
  find.value = s.q
  head.append(h, find)
  const table = el('div', 'wTable'); table.setAttribute('role', 'table'); table.setAttribute('aria-labelledby', 'wProjH')
  const cols = [['name', 'nav.colName'], ['owner', 'nav.colOwner'], ['files', 'nav.colFiles'], ['modified', 'nav.colModified']]
  const hr = el('div', 'wTr wTh'); hr.setAttribute('role', 'row')
  for (const [key, label] of cols) {
    const th = el('button', 'wTc wc-' + key); th.type = 'button'; th.setAttribute('role', 'columnheader')
    const on = s.sort === key
    th.setAttribute('aria-sort', on ? (s.dir > 0 ? 'ascending' : 'descending') : 'none')
    th.title = t('nav.sortBy', { col: t(label) })
    const ic = el('span', 'wSortIco'); ic.innerHTML = welcomeIcon(wIco(on ? (s.dir > 0 ? 'up' : 'down') : 'sort'), 12)
    th.append(el('span', null, t(label)), ic)
    th.onclick = () => { if (s.sort === key) s.dir = -s.dir; else { s.sort = key; s.dir = key === 'name' || key === 'owner' ? 1 : -1 } paintWelcome(); $('welcome').querySelector('.wc-' + key)?.focus() }
    hr.append(th)
  }
  const body = el('div', 'wTbody'); body.setAttribute('role', 'rowgroup')
  const paintBody = () => {
    body.replaceChildren()
    const rows = homeRows()
    for (const r of rows) {
      const tr = el('button', 'wTr wProj'); tr.type = 'button'; tr.setAttribute('role', 'row')
      tr.dataset.projectId = r.p.id
      const name = el('span', 'wTc wc-name'); name.setAttribute('role', 'cell')
      const ic = el('span', 'wIco'); ic.innerHTML = treeIcon('project')
      name.append(ic, el('span', 'wRowTitle', r.p.title))
      const owner = el('span', 'wTc wc-owner', r.owner || t('nav.you')); owner.setAttribute('role', 'cell')
      const files = el('span', 'wTc wc-files', String(r.n)); files.setAttribute('role', 'cell')
      const when = el('span', 'wTc wc-modified', r.at ? ago(r.at) : ''); when.setAttribute('role', 'cell')
      tr.append(name, owner, files, when)
      tr.onclick = () => openProject(r.p.id).catch(e => toast(e.message))
      body.append(tr)
    }
    if (!rows.length) body.append(el('p', 'wEmpty', t(projects.length ? 'nav.homeNone' : 'nav.homeEmpty')))
  }
  find.oninput = () => { s.q = find.value; paintBody() }
  find.onkeydown = e => { if (e.key === 'ArrowDown') { const first = body.querySelector('.wProj'); if (first) { e.preventDefault(); first.focus() } } }
  paintBody()
  table.append(hr, body)
  card.append(head, table)
  return card
}
function landingProposalState() {
  if (!window.__landingProposals) window.__landingProposals = { pid: '', count: -1, list: null, loading: '' }
  return window.__landingProposals
}
function loadLandingProposals(pid, count) {
  const st = landingProposalState()
  const key = pid + ':' + count
  if (st.loading === key) return
  st.loading = key
  api('GET', '/api/projects/' + pid + '/proposals').then(r => {
    if (st.loading !== key) return
    st.pid = pid; st.count = count; st.list = r.packages || []; st.loading = ''
    if (welcomeOn() && navState().landing === pid) paintWelcome()
  }).catch(() => { if (st.loading === key) st.loading = '' })
}
function projectLandingProposals(p) {
  const pending = typeof pendingProposals !== 'undefined' ? pendingProposals[p.id] || 0 : 0
  if (!pending) return null
  const st = landingProposalState()
  if (st.pid !== p.id || st.count !== pending) loadLandingProposals(p.id, pending)
  const list = st.pid === p.id && st.list ? st.list : null
  const rows = list && list.length
    ? list.map(pkg => welcomeRow(
      welcomeIcon(wIco('proposal'), 14),
      pkg.title,
      typeof packageSummary === 'function' ? packageSummary(pkg) : '',
      ago(pkg.updated_at),
      () => openTopPackage({ project: p.id, id: pkg.id }),
    ))
    : [welcomeRow(
      welcomeIcon(wIco('proposal'), 14),
      typeof pendingText === 'function' ? pendingText(pending) : String(pending),
      '',
      '',
      () => choosePackage(p.id, $('welcome').querySelector('#wPropH') || document.activeElement),
    )]
  return welcomeCard('wPropH', t('packages.choose'), rows)
}
function projectLanding(p) { // no main document: say so, list open proposals and the .typ files that can become one
  const inner = el('div', 'wInner')
  const head = el('div', 'wHead')
  head.append(el('h1', 'wTitle', p.title), el('p', 'wSub', t('nav.noMainLead')))
  inner.append(head)
  const proposals = projectLandingProposals(p)
  if (proposals) inner.append(proposals)
  const typ = navEntries(p).filter(e => /\.typ$/i.test(e.path)).sort((a, b) => navCmp(a.path, b.path))
  const rows = typ.map(e => {
    const line = el('div', 'wLine')
    line.append(welcomeRow(treeIcon('typ'), navBase(e.path), navDir(e.path), '', () => openEntry(p, e)))
    if (projectEditable(p)) {
      const set = el('button', 'wBtn wSmall', t('nav.setMain')); set.type = 'button'
      set.onclick = () => setMainDoc(p, e.path).catch(err => toast(err.message))
      line.append(set)
    }
    return line
  })
  inner.append(welcomeCard('wMainH', t('nav.noMainTitle'), rows.length ? rows : [el('p', 'wEmpty', t('nav.noTypFiles'))]))
  return inner
}
async function setMainDoc(p, path) {
  const r = await api('PUT', `/api/projects/${p.id}/main`, { path })
  const fresh = await refreshProject(p.id)
  const e = fresh && (navDocEntry(fresh, r.main_doc) || navEntry(fresh, r.main_path || path))
  if (e) await openEntry(fresh, e)
}
function paintWelcome() {
  const box = $('welcome')
  if (!box || !welcomeOn()) return
  const held = document.activeElement && box.contains(document.activeElement) && document.activeElement.classList.contains('wFind')
  const landing = navState().landing && currentProject()
  if (landing && landing.id === navState().landing) {
    box.onkeydown = welcomeKeys
    box.replaceChildren(projectLanding(landing))
    return
  }
  const inner = el('div', 'wInner')
  const head = el('div', 'wHead')
  const titleRow = el('div', 'wTitleRow'); titleRow.append(el('h1', 'wTitle', t('docs.wTitle')))
  head.append(titleRow, el('p', 'wSub', t('docs.wLead')))
  const acts = el('div', 'wActs')
  const create = welcomeButton(t('docs.wNew'), 'new', () => newProjectFromMenu(), 'wBtn'); create.classList.add('wPrimary')
  acts.append(create, welcomeButton(t('docs.wImport'), 'upload', () => $('docPick').click(), 'wBtn'))
  const tut = lastOwn.find(x => x.title === 'Tutorial')
  if (tut) titleRow.append(welcomeButton(t('docs.wTutorial'), 'book', () => openDoc(tut.id), 'wLink'))
  inner.append(head, acts)
  const inbox = welcomeInboxCard()
  if (inbox) inner.append(inbox)
  inner.append(homeTable())
  box.onkeydown = welcomeKeys
  box.replaceChildren(inner)
  if (held) { const f = box.querySelector('.wFind'); f.focus(); f.setSelectionRange(f.value.length, f.value.length) }
}
