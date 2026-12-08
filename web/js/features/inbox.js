// --- Inbox (bell, top right): mentions, proposals, change notices; click goes to the place ---
let inboxItems = [], inboxUnread = 0
async function loadInbox() {
  loadWatch().catch(() => {})
  const d = await api('GET', '/api/notifications')
  inboxItems = d.items; inboxUnread = d.unread
  paintInboxBadge()
  if (welcomeOn()) paintWelcome()
  if ($('inboxPop').style.display !== 'none') renderInbox()
}
function paintInboxBadge() {
  const b = $('inboxBtn'), n = $('inboxN')
  n.hidden = !inboxUnread
  n.textContent = inboxUnread > 99 ? '99+' : String(inboxUnread)
  const label = t('inbox.title') + (inboxUnread ? ' (' + inboxUnread + ')' : '')
  b.title = label; b.setAttribute('aria-label', label)
}
const ICO_COMMENT = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 3h11v7h-5.5L4.5 13v-3H2.5z"/></svg>'
const ICO_SHARE_IN = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="5.5" cy="5" r="2.3"/><path d="M1.8 13c.3-2.2 1.9-3.5 3.7-3.5s3.4 1.3 3.7 3.5"/><path d="M11.5 5.2v4M9.5 7.2h4"/></svg>'
const REVIEW_VERDICTS = { // the server stores "<verdict>: <title>" (services/change_packages.py), keyed here by its words
  accepted: 'inbox.reviewedAccepted', partly_accepted: 'inbox.reviewedPartly', rejected: 'inbox.reviewedRejected',
  partly_accepted_some_rejected: 'inbox.reviewedPartlyRejected', discarded: 'inbox.reviewedDiscarded',
}
function reviewedText(it) {
  const cut = (it.text || '').indexOf(': '), key = cut > 0 && REVIEW_VERDICTS[it.text.slice(0, cut).split(/[ ,]+/).join('_')]
  return key ? t(key, { actor: it.actor, project: it.project_title || '', title: it.text.slice(cut + 2) }) : it.text
}
function inboxText(it) {
  const v = { actor: it.actor, project: it.project_title || '', title: it.text }
  return it.type === 'reviewed' ? reviewedText(it)
    : it.type === 'mention' ? t('inbox.mention', v)
    : it.type === 'comment' ? t('inbox.comment', v)
    : it.type === 'share' ? t('inbox.share', v)
    : it.type === 'joined' ? t('inbox.joined', v)
    : it.type === 'proposal' ? t('inbox.proposal', v)
    : it.type === 'changes' ? t('inbox.changes', v) : it.text
}
function inboxSub(it) {
  if (it.type === 'mention' || it.type === 'comment') return it.text
  if (it.type === 'changes') return t('inbox.changesSub')
  if (it.type === 'share' || it.type === 'joined') return ({ editor: t('common.roleEditor'), reviewer: t('common.roleReviewer') })[it.text] || ''
  return ''
}
function renderInbox() {
  const p = $('inboxPop'); p.replaceChildren()
  const top = el('div', 'sTop'), all = el('button', null, t('inbox.readAll')), clear = el('button', null, t('inbox.clearAll'))
  all.disabled = !inboxUnread
  clear.disabled = !inboxItems.length
  all.onclick = async () => { try { await api('POST', '/api/notifications/read-all'); await loadInbox() } catch (e) { toast(e.message) } }
  clear.onclick = async () => { try { clear.disabled = true; await api('DELETE', '/api/notifications'); await loadInbox() } catch (e) { clear.disabled = false; toast(e.message) } }
  top.append(el('b', null, t('inbox.title')), all, clear); p.appendChild(top)
  if (!inboxItems.length) { p.appendChild(el('div', 'histEmpty', t('inbox.empty'))); return }
  let lastDay = ''
  inboxItems.forEach(it => {
    const day = dayLabel(it.created_at)
    if (day !== lastDay) { p.appendChild(el('div', 'inDay', day)); lastDay = day }
    const row = el('div', 'inItem' + (it.is_read ? '' : ' unread'))
    const ty = el('span', 'ty')
    if (it.type === 'mention') ty.textContent = '@'
    else ty.innerHTML = it.type === 'proposal' ? ICO_EDIT
      : it.type === 'comment' ? ICO_COMMENT
      : it.type === 'share' || it.type === 'joined' ? ICO_SHARE_IN
      : '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="5.5"/><path d="M8 5.5V8l1.8 1.2"/></svg>'
    const tx = el('span', 'tx'); tx.appendChild(el('span', 'ln', inboxText(it)))
    const sub = inboxSub(it)
    if (sub) tx.appendChild(el('span', 'sub', sub))
    const dismiss = icoBtn('inDismiss', ICO_X); dismiss.type = 'button'
    dismiss.title = t('inbox.dismiss'); dismiss.setAttribute('aria-label', dismiss.title)
    dismiss.onclick = async e => {
      e.stopPropagation(); dismiss.disabled = true
      try { await api('DELETE', `/api/notifications/${it.id}`); await loadInbox() } catch (err) { dismiss.disabled = false; toast(err.message) }
    }
    row.append(ty, tx, el('span', 'tm', ago(it.created_at)), dismiss)
    const open = () => goInbox(it).catch(e => toast(e.message))
    row.onclick = open; kb(row, open)
    p.appendChild(row)
  })
}
$('inboxBtn').onclick = e => { e.stopPropagation(); if (showPop('inboxPop')) { renderInbox(); loadInbox().catch(() => {}) } }
async function inboxLeaveSession() { return !window.changeSession || await endChangeSession() }
async function goInbox(it) {
  hidePops()
  const read = () => { if (!it.is_read) api('POST', `/api/notifications/${it.id}/read`).then(loadInbox).catch(() => {}) } // only once the user got there: a declined leave keeps it unread
  if (it.type === 'proposal') {
    if (await openTopPackage({ project: it.project_id, id: it.ref })) read()
    return
  }
  if (it.type === 'mention' || it.type === 'comment') {
    const s = window.changeSession, pkg = it.package_id || ''
    if (s && s.package?.id !== pkg && !await inboxLeaveSession()) return
    if (it.doc_id !== docId) { await openDoc(it.doc_id); if (docId !== it.doc_id) return }
    if (activeFile !== (it.path || '') && !await switchTab(it.path || '')) return // a module comment opens its file
    if (pkg && window.changeSession?.package?.id !== pkg) {
      const proposal = await api('GET', `/api/projects/${it.project_id}/proposals/${pkg}`).catch(e => { if (e.status === 404) return null; throw e })
      if (!proposal) { toast(t('inbox.gone')); return }
      if (it.doc_id !== docId || !await startChangeSession(proposal, it.project_id)) return
    }
    if (pkg && window.changeSession?.original) {
      window.changeSession.original = false
      await sessionActivate()
    }
    read()
    await loadComments(true)
    if (it.doc_id !== docId || pkg !== commentPackage()) return
    const th = threads.find(x => x.id === it.ref) || threads.find(x => (x.replies || []).some(r => r.id === it.ref))
    if (!th) { toast(t('inbox.gone')); return }
    await jumpThread(th)
    return
  }
  if (it.type === 'changes') { if (await openProjectChanges(it.project_id, it.project_title)) read(); return }
  if (it.type === 'share' || it.type === 'joined') {
    if (it.doc_id) { if (await inboxLeaveSession()) { await openDoc(it.doc_id); if (docId === it.doc_id) read() } return }
    let row = [...(lastOwn || []), ...(lastShared || [])].find(x => x.project_id === it.project_id)
    if (!row) { await sidebar(); row = [...(lastOwn || []), ...(lastShared || [])].find(x => x.project_id === it.project_id) }
    if (!row) { toast(t('projects.openLinkedDoc')); return }
    if (await inboxLeaveSession()) { await openDoc(row.id); if (docProject === it.project_id) read() }
    return
  }
  if (it.type === 'reviewed' && docProject !== it.project_id) { // verdict on your proposal: the package is usually gone, the project is where it landed
    const row = [...(lastOwn || []), ...(lastShared || [])].find(x => x.project_id === it.project_id)
    if (!row) { toast(t('projects.openLinkedDoc')); return }
    if (!await inboxLeaveSession()) return
    await openDoc(row.id)
    if (docProject !== it.project_id) return // declined leaving a draft: stays unread
  }
  read()
}
async function openProjectChanges(pid, name = '') { // everything that changed since the user last looked
  if (docProject !== pid) { // show the project behind the dialog
    const row = [...(lastOwn || []), ...(lastShared || [])].find(x => x.project_id === pid)
    if (row && window.changeSession && !await endChangeSession()) return false // stayed in the session: no dialog, nothing marked seen
    if (row) { await openDoc(row.id); if (docProject !== pid) return false } // declined leaving a draft
  }
  const url = `/api/projects/${pid}/snapshots`
  const w = await api('GET', `/api/projects/${pid}/watch`)
  if (!w.base) { toast(t('inbox.noBase')); return }
  const list = (await api('GET', url)).snapshots
  return await openChanges({ url, sid: w.base, list,
    onClose: () => api('POST', `/api/projects/${pid}/watch/seen`).then(loadInbox).catch(() => {}) }) !== false
}
// --- watch level per project: bell on the project row, small check-mark menu (like GitHub "Watch") ---
let watchLevels = {} // project id -> 'mentions' | 'proposals' | 'all' (missing = default)
const WATCH_DEFAULT = 'proposals'
const BELL = '<path d="M8 2.2a4 4 0 0 0-4 4c0 3-1.5 4.3-1.5 4.3h11S12 9.2 12 6.2a4 4 0 0 0-4-4z"', BELL_CLAPPER = '<path d="M6.5 13a1.5 1.5 0 0 0 3 0"/>'
const ICO_BELL = svgI(`${BELL}/>${BELL_CLAPPER}`)
const ICO_BELL_ALL = svgI(`${BELL} fill="currentColor"/>${BELL_CLAPPER}`)
const ICO_BELL_OFF = svgI(`${BELL}/>${BELL_CLAPPER}<path d="M2 2l12 12"/>`)
const watchIcon = l => l === 'all' ? ICO_BELL_ALL : l === 'mentions' ? ICO_BELL_OFF : ICO_BELL
const watchLabel = l => l === 'all' ? t('inbox.lvlAll') : l === 'mentions' ? t('inbox.lvlMentions') : t('inbox.lvlProposals')
const watchSub = l => l === 'all' ? t('inbox.lvlAllSub') : l === 'mentions' ? t('inbox.lvlMentionsSub') : t('inbox.lvlProposalsSub')
async function loadWatch() {
  const d = await api('GET', '/api/watch')
  const next = Object.fromEntries(d.projects.filter(w => w.level !== WATCH_DEFAULT).map(w => [w.project_id, w.level])) // defaults are implicit: no repaint when nothing differs
  if (JSON.stringify(next) === JSON.stringify(watchLevels)) return // no repaint on every inbox event
  watchLevels = next
  if (!document.querySelector('aside input.renameInput')) { paintOwn(); paintShared(lastShared) }
}
function closeWatchBox(restoreFocus = false) {
  const box = document.getElementById('watchBox')
  if (!box) return
  box._watchCleanup?.() // document listeners must not outlive the menu
  box.remove()
  const btn = box._watchBtn
  if (btn && btn.isConnected) {
    // Focus first: row actions are visibility:hidden unless hovered or focused,
    // so after clearing menu-open only the new focus keeps the button visible.
    if (restoreFocus) { try { btn.focus({ preventScroll: true }) } catch (e) {} }
    btn.setAttribute('aria-expanded', 'false')
    if (!restoreFocus) btn.blur()
    btn.closest('aside .doc, aside .fhd, aside h3')?.classList.remove('menu-open')
  }
}
window.closeWatchBox = closeWatchBox // classic ui-layer closes it too: its document listeners must go with it
function openWatchBox(p, btn) {
  const was = document.getElementById('watchBox'); const same = was && was.dataset.project === p.id
  if (same) { closeWatchBox(true); return } // second click closes, keyboard focus stays on the bell
  closeWatchBox()
  if (window.closeFloatPanels) window.closeFloatPanels('watch')
  const box = el('div'); box.id = 'watchBox'; box.dataset.project = p.id; box.setAttribute('role', 'menu')
  box._watchBtn = btn
  box.setAttribute('aria-label', t('inbox.watchMenu'))
  const curLevel = () => watchLevels[p.id] || WATCH_DEFAULT // live: the box stays open across changes
  ;['mentions', 'proposals', 'all'].forEach(l => {
    const row = el('button', 'wItem'); row.type = 'button'; row.setAttribute('role', 'menuitemradio'); row.dataset.level = l; row.setAttribute('aria-checked', String(l === curLevel()))
    row.title = watchSub(l) // explanation on hover only
    row.append(el('i', 'ck', l === curLevel() ? '✓' : ''), el('span', 'ln', watchLabel(l)))
    row.onclick = async e => {
      e.stopPropagation()
      if (l === curLevel()) return
      try {
        await api('PUT', `/api/projects/${p.id}/watch`, { level: l })
        if (l === WATCH_DEFAULT) delete watchLevels[p.id]; else watchLevels[p.id] = l
        box.querySelectorAll('.wItem').forEach(item => { const on = item.dataset.level === l; item.setAttribute('aria-checked', String(on)); item.querySelector('.ck').textContent = on ? '✓' : '' })
        const live = btn && btn.isConnected ? btn : [...document.querySelectorAll('[data-project-id]')].find(g => g.dataset.projectId === p.id)?.querySelector('button[data-watch-btn]')
        if (live) { live.innerHTML = watchIcon(l); live.title = t('inbox.watchBtn', { level: watchLabel(l) }); live.setAttribute('aria-label', live.title); live.setAttribute('aria-expanded', 'true') }
      } catch (err) { toast(err.message) }
    }
    box.appendChild(row)
  })
  document.body.appendChild(box)
  const r = btn.getBoundingClientRect(), w = box.offsetWidth
  box.style.top = Math.min(r.bottom + 4, innerHeight - box.offsetHeight - 8) + 'px'
  box.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px'
  btn.setAttribute('aria-expanded', 'true')
  btn.closest('aside .doc, aside .fhd, aside h3')?.classList.add('menu-open')
  const off = e => {
    const bell = e.target.closest && e.target.closest('[data-watch-btn]')
    if (bell && bell.dataset && 'watchBtn' in bell.dataset) return // the bell's click toggles; pointerdown must not pre-close
    if (!box.contains(e.target)) closeWatchBox()
  }
  const esc = e => {
    if (e.key === 'Escape') { e.stopPropagation(); closeWatchBox(true); return }
    const items = [...box.querySelectorAll('.wItem')], at = items.indexOf(document.activeElement)
    if (at < 0 || !['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return
    e.preventDefault(); e.stopPropagation() // menu keys: roving focus over the three levels
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? items.length - 1 : (at + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length
    items[next].focus()
  }
  box._watchCleanup = () => {
    document.removeEventListener('pointerdown', off, true)
    document.removeEventListener('keydown', esc, true)
    box._watchCleanup = null
  }
  document.addEventListener('pointerdown', off, true)
  document.addEventListener('keydown', esc, true)
  box.querySelector('.wItem').focus()
}
