// --- PWA: offline bar (no service worker since 2026-10-03; plain HTTP caching) ---
const offBar = $('offline'); const updOff = () => { offBar.style.display = navigator.onLine === false ? 'block' : 'none' }
addEventListener('online', updOff); addEventListener('offline', updOff); updOff()
addEventListener('online', () => { try { updConn() } catch (e) {} }) // repaint calmly, no toast
addEventListener('offline', () => { try { updConn() } catch (e) {} }) // WS drops too: status flips to Offline at once
// --- Share as popup next to comment button (not sidebar) ---
let shares = [], shareAgents = [], shareProjectRole = '', shareN = 0, invN = 0, readTokN = 0
async function loadShares() {
  const id = ++shareN, doc = docId, project = docProject
  let next
  try {
    const result = await api('GET', project ? `/api/projects/${project}` : `/api/docs/${doc}`)
    next = project ? result.members : result.shares
    if (project && result.role === 'owner') {
      const detail = await api('GET', `/api/docs/${doc}`)
      const members = new Set((next || []).map(m => m.username))
      next = [...(next || []), ...(detail.shares || []).filter(m => !members.has(m.username)).map(m => ({ ...m, doc_id: doc }))]
    }
    if (id !== shareN || doc !== docId || project !== docProject) return
    shareProjectRole = project ? result.role : ''
    shareAgents = result.agents || []
  } catch (e) {
    if (id === shareN && doc === docId) $('sharePop').replaceChildren(el('div', 'empty', t('common.requestFailed') + ': ' + e.message))
    return
  }
  if (id !== shareN || doc !== docId || project !== docProject) return
  shares = next
  renderShares()
}
function roleSel(cur) { // Reviewer/Editor options, translated labels, backend values untouched
  const s = el('select')
  ;[['reviewer', t('common.roleReviewer')], ['editor', t('common.roleEditor')]].forEach(([v, lab]) => {
    const o = el('option', null, lab); o.value = v; if (v === cur) o.selected = true; s.appendChild(o)
  })
  return s
}
function renderShares() {
  const doc = docId, project = docProject
  if (!doc || (project ? shareProjectRole !== 'owner' : docRole !== 'owner') || openedTrashed) { $('sharePop').style.display = 'none'; return } // not shareable here: no stale list behind an open pop
  const shareUrl = project ? `/api/projects/${project}/members` : `/api/docs/${doc}/share`
  const p = $('sharePop'); p.replaceChildren()
  const top = el('div', 'sTop')
  const close = icoBtn(null, ICO_X); close.title = t('common.close'); close.setAttribute('aria-label', close.title)
  close.onclick = e => { e.stopPropagation(); p.style.display = 'none' }
  top.append(el('b', null, t('share.title')), close); p.appendChild(top)
  const row = el('div', 'row')
  const inp = el('input'); inp.placeholder = t('share.userPh'); inp.setAttribute('aria-label', t('share.userPh'))
  const sel = roleSel('reviewer'); sel.setAttribute('aria-label', t('common.roleAria'))
  const ok = icoBtn('shareGo', ICO_PLUS); ok.title = t('share.add'); ok.setAttribute('aria-label', ok.title)
  const go = () => { if ((doc !== docId || project !== docProject) || ok.disabled || !inp.value.trim()) return; ok.disabled = true; api('POST', shareUrl,
    { username: inp.value.trim(), role: sel.value })
    .then(() => { if (doc === docId) { inp.value = ''; loadShares() } }).catch(e => toast(e.status === 400 ? t('share.addFailed') : e.message)).finally(() => ok.disabled = false) }
  ok.onclick = go; inp.onkeydown = e => { if (e.key === 'Enter') go() }
  row.append(inp, sel, ok); p.appendChild(row)
  const list = el('div'); list.id = 'shares'
  shares.filter(s => s.role !== 'owner').forEach(s => {
    const div = el('div')
    const memberUrl = s.doc_id ? `/api/docs/${s.doc_id}/share` : shareUrl
    div.appendChild(el('span', 'who', s.username + (s.doc_id ? ' / ' + t('projects.documentOnly') : '') + ' '))
    const rs = roleSel(s.role); rs.setAttribute('aria-label', t('share.roleFor', { user: s.username })) // role editable inline (same endpoint as invite)
    rs.onchange = async () => {
      if (s.role === 'editor' && rs.value === 'reviewer' && !await ask(t('share.downgradeConfirm'), { noInput: true, danger: true, ok: t('share.downgrade') })) { rs.value = s.role; return }
      if (doc !== docId || project !== docProject) return
      api('POST', memberUrl, { username: s.username, role: rs.value })
        .then(() => { if (doc === docId) loadShares() }).catch(e => { rs.value = s.role; toast(e.message) })
    }
    const x = icoBtn(null, ICO_X); x.title = t('share.removeShare'); x.setAttribute('aria-label', x.title)
    x.onclick = async () => {
      const warning = project && !s.doc_id ? t('projects.removeMemberWarning') : ''
      if (!await ask([t('share.removeConfirm', { user: s.username }), warning].filter(Boolean).join('\n'), { noInput: true, danger: true, ok: t('share.remove') })) return
      if (doc !== docId || project !== docProject) return
      api('DELETE', memberUrl + '/' + encodeURIComponent(s.username)).then(() => { if (doc === docId) loadShares() }).catch(e => toast(e.message))
    }
    div.append(rs, x); list.appendChild(div)
  })
  for (const { name, owner } of shareAgents) {
    const agent = el('div', 'shareAgent')
    agent.appendChild(el('span', 'who', agentLabel(name, owner)))
    list.appendChild(agent)
  }
  p.appendChild(list)
  renderInviteLinks(p, project ? `/api/projects/${project}` : `/api/docs/${doc}`, !!project)
  renderReadLinks(p, doc)
  loadMembers()
}
const ICO_LINK = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6.8 9.2a3 3 0 0 0 4.2 0l2-2a3 3 0 0 0-4.2-4.2l-.7.7"/><path d="M9.2 6.8a3 3 0 0 0-4.2 0l-2 2a3 3 0 0 0 4.2 4.2l.7-.7"/></svg>'
function linkBox() { // created link: shown once with a copy button (the server keeps only its hash)
  const box = el('div', 'row readLinkBox'); box.style.display = 'none'
  const code = el('code', 'readLinkUrl')
  const copy = icoBtn('ghost', ICO_DUP); copy.type = 'button'; copy.title = t('share.copyLink'); copy.setAttribute('aria-label', copy.title)
  box.append(code, copy)
  code.onclick = () => { const s = getSelection(), r = document.createRange(); r.selectNodeContents(code); s.removeAllRanges(); s.addRange(r) }
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(code.textContent); toast(t('common.copied')) }
    catch (e) {
      code.click()
      let ok = false
      try { ok = document.execCommand('copy') } catch (_) {}
      toast(ok ? t('common.copied') : t('common.copyFailed'), null, null, ok ? 0 : 5000, ok ? undefined : 'error')
    }
  }
  return { box, show: url => { code.textContent = url; code.title = url; box.style.display = '' } }
}
function linkSection(p, title, hint) { // section head: the explanation sits in its tooltip, not in the popover
  const head = el('b', 'shareSec', title); head.title = hint; p.appendChild(head)
  const row = el('div', 'row readCreateRow')
  const btn = icoBtn('ghost', ICO_PLUS); btn.title = t('share.createLink') + ' – ' + hint; btn.setAttribute('aria-label', t('share.createLink'))
  return { row, btn }
}
async function linkBusy(btn, fn) { // one request at a time; the icon stays, the button only greys out
  if (btn.disabled) return
  btn.disabled = true
  try { await fn() } catch (e) { toast(e.message) } finally { btn.disabled = false }
}
const shortDate = iso => { try { return new Date(iso).toLocaleDateString(document.documentElement.lang || undefined, { day: '2-digit', month: '2-digit' }) } catch (e) { return (iso || '').slice(5, 10) } }
function renderInviteLinks(p, base, project) { // join links: project links add the person as a member, doc links share one document
  const doc = docId
  const { row, btn } = linkSection(p, t('share.inviteTitle'), t(project ? 'share.inviteProjectHint' : 'share.inviteHint'))
  const sel = roleSel('reviewer'); sel.setAttribute('aria-label', t('common.roleAria'))
  const link = linkBox()
  btn.onclick = () => doc === docId && linkBusy(btn, async () => {
    const r = await api('POST', base + '/invite', { role: sel.value })
    if (doc !== docId || !link.box.isConnected) return
    link.show(location.origin + '/?join=' + r.token)
    loadInvites(base)
  })
  row.append(sel, btn); p.appendChild(row)
  p.appendChild(link.box)
  const list = el('div'); list.id = 'invList'; p.appendChild(list)
  loadInvites(base)
}
function renderReadLinks(p, doc) { // account-less read-only links (/api/docs/{id}/read-token*)
  const { row, btn } = linkSection(p, t('share.readTitle'), t('share.readHint'))
  const exp = el('select'); exp.setAttribute('aria-label', t('share.readExpiry'))
  ;[['', t('share.readNever')], ['7', t('share.readDays', { n: 7 })], ['30', t('share.readDays', { n: 30 })], ['90', t('share.readDays', { n: 90 })]].forEach(([v, lab]) => {
    const o = el('option', null, lab); o.value = v; exp.appendChild(o)
  })
  const link = linkBox()
  btn.onclick = () => doc === docId && linkBusy(btn, async () => {
    const r = await api('POST', `/api/docs/${doc}/read-token`, exp.value ? { expires_in_days: +exp.value } : {})
    if (doc !== docId || !link.box.isConnected) return
    link.show(location.origin + '/?read=' + r.token)
    loadReadTokens()
  })
  row.append(exp, btn); p.appendChild(row)
  p.appendChild(link.box)
  const list = el('div'); list.id = 'readList'; p.appendChild(list)
  loadReadTokens()
}
async function loadReadTokens() {
  const box = $('readList')
  if (!box || !docId) return
  const id = ++readTokN, doc = docId
  let list = []
  try { list = (await api('GET', `/api/docs/${doc}/read-tokens`)).tokens } catch (e) { console.warn('read-tokens', e); return }
  if (id !== readTokN || doc !== docId) return
  box.replaceChildren()
  list.forEach(tok => {
    const div = el('div', 'readRow')
    const ico = el('span', 'readRowIco'); ico.innerHTML = ICO_LINK
    const label = tok.expires_at ? t('share.readRowExp', { exp: shortDate(tok.expires_at) }) : t('share.readRow', { date: shortDate(tok.created_at) })
    const who = el('span', 'who', label); who.title = (tok.created_at || '').slice(0, 10)
    const x = icoBtn(null, ICO_X); x.title = t('share.revoke'); x.setAttribute('aria-label', x.title)
    x.onclick = () => api('DELETE', `/api/docs/${doc}/read-tokens/${tok.hint}`).then(() => { if (doc === docId) loadReadTokens() }).catch(e => toast(e.message))
    div.append(ico, who, x); box.appendChild(div)
  })
}
async function loadInvites(base) { // open links: display + revoke only (link only at creation)
  const box = $('invList')
  if (!box || !docId) return
  const id = ++invN, doc = docId
  let list = []
  try { list = (await api('GET', base + '/invites')).invites } catch (e) { console.warn('invites failed', e); return }
  if (id !== invN || doc !== docId) return
  box.replaceChildren()
  list.forEach(inv => {
    const div = el('div', 'readRow')
    const ico = el('span', 'readRowIco'); ico.innerHTML = ICO_LINK
    const roleName = ({ editor: t('common.roleEditor'), reviewer: t('common.roleReviewer') })[inv.role] || inv.role
    const who = el('span', 'who', t('share.inviteRow', { role: roleName, date: shortDate(inv.created_at) })); who.title = t('share.inviteRowTip', { date: (inv.created_at || '').slice(0, 10) })
    const x = icoBtn(null, ICO_X); x.title = t('share.revoke'); x.setAttribute('aria-label', x.title)
    x.onclick = () => api('DELETE', `${base}/invites/${inv.hint}`).then(() => { if (doc === docId) loadInvites(base) }).catch(e => toast(e.message))
    div.append(ico, who, x); box.appendChild(div)
  })
}
async function checkJoin() { // redeem ?join=TOKEN invite link via POST body (no token in URL/logs); returns doc id or null
  const j = new URLSearchParams(location.search).get('join')
  if (!j) return null
  history.replaceState(null, '', location.pathname) // always clear: never leave token in URL/history, even on error
  try {
    const r = await api('POST', '/api/join', { token: j })
    if (r.project) await sidebar().catch(() => {}) // the new project shows up before its document opens
    if (r.id) await openDoc(r.id)
    else toast(t('share.joinedEmpty'))
    return r.id || r.project
  }
  catch (e) { toast(e.message); return null }
}
function checkInvite() { // ?invite=CODE opens registration view with code prefilled (never auto-submits, never leaves token in URL)
  const q = new URLSearchParams(location.search)
  if (!q.has('invite')) return
  const code = (q.get('invite') || '').trim()
  q.delete('invite')
  const rest = q.toString()
  history.replaceState(null, '', location.pathname + (rest ? '?' + rest : '')) // clear token, keep ?join= for checkJoin
  if (!code) return
  if (!regMode) $('mode').click()
  $('inv').value = code
}
$('shareBtn').onclick = e => {
  e.stopPropagation()
  if (showPop('sharePop')) { $('sharePop').replaceChildren(el('div', 'empty', t('settings.loading'))); loadShares() } // never show the previous document's members
}
document.addEventListener('click', e => {
  if (e.target.closest('#modal,#toast,#menu,#submenu,[role^=menuitem]')) return // dialogs, the undo toast and a row menu opened from a popover own their clicks (a menu row is already detached when this runs)
  for (const p of Object.keys(POP_BTN)) { // click outside closes (one loop not 5 blocks)
    const box = $(p), triggers = popTriggers(p)
    if (box && box.style.display !== 'none' && ![...triggers].some(t => t.contains(e.target)) && !box.contains(e.target)) {
      box.style.display = 'none'
      triggers.forEach(t => t.setAttribute('aria-expanded', 'false'))
    }
  }
  const pop = $('pop') // click outside closes, never with text draft (highlight/tooltip opens, not closes)
  if (pop && popAnchor != null && pop.style.display !== 'none' && Date.now() - popT > 300 && !e.target.closest('#pop,.cm-gutters,#cNew,.cm-hl,[data-suggestion-change],[data-suggestion-id],.cm-tooltip')
      && ![...pop.querySelectorAll('input,textarea')].some(i => i.value.trim()))
    closePop()
})
