// downloads: source as .typ, preview as PDF; server options (standard/pages/ppi) with client fallback
const dlName = ext => ((docTitle || $('title').textContent || t('downloads.untitled')).replace(/[^\p{L}\p{N}._-]+/gu, '_')) + ext // unicode names kept, rest _
const dlBlob = (blob, name) => {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob); a.download = name; a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 5000)
}
const expName = (cd, fb) => {
  const m = (cd || '').match(/filename="([^"]+)"/)
  return m ? m[1] : fb
}
async function expServer(fmt, o) { // CLI sandbox: standards/pages/ppi (WASM cannot do them)
  const doc = docId, epoch = openN, name = dlName('.' + fmt)
  if (!await flushTab() || doc !== docId || epoch !== openN) throw new Error(t('downloads.saveBeforeExport'))
  const q = new URLSearchParams({ format: fmt })
  if (o.std && o.std !== 'none') q.set('pdf_standard', o.std)
  if (o.pages) q.set('pages', o.pages)
  if (o.ppi) q.set('ppi', String(o.ppi))
  const r = await fetch('/api/docs/' + doc + '/export?' + q, { method: 'POST' })
  if (!r.ok) throw new Error(expMsg(await r.text()))
  dlBlob(new Blob([await r.blob()], { type: r.headers.get('content-type') || 'application/octet-stream' }), expName(r.headers.get('content-disposition'), name))
}
function expMsg(raw) { // {"detail": "..."} or {"detail": {"message": ...}} -> readable line
  try {
    const d = JSON.parse(raw).detail
    return String((d && d.message) || d || raw).slice(0, 160)
  } catch (e) { return raw.slice(0, 160) }
}
const DL_PNG_PPP = 2 // 144 dpi, whatever the preview zoom
function expPagesError(spec, total) { // '' when the page list is valid, else a message for the dialog
  if (!spec) return ''
  const parts = spec.split(',').map(x => x.trim())
  if (parts.some(x => !/^\d+(\s*-\s*\d*)?$/.test(x))) return t('downloads.expPagesBad')
  const nums = parts.flatMap(x => x.split('-').map(n => n.trim()).filter(Boolean).map(Number))
  if (nums.some(n => n < 1) || total && nums.some(n => n > total)) return t('downloads.expPagesRange', { n: total || 1 })
  return ''
}
async function dlPngClient() { // page currently in view, rendered by the engine
  if (!docId) return
  const doc = docId, epoch = openN, filename = dlName('.png')
  const slots = pvSlots.filter(s => s.isConnected)
  if (!slots.length) { toast(t('downloads.noRender'), () => $('dlPng').click()); return }
  const pr = $('preview').getBoundingClientRect()
  let slot = slots[0], best = -Infinity
  for (const x of slots) { const r = x.getBoundingClientRect(), vis = Math.min(r.bottom, pr.bottom) - Math.max(r.top, pr.top); if (vis > best) { best = vis; slot = x } }
  const n = +slot.dataset.page
  let b = null
  try { b = ((await pvJob({ cmd: 'render', pages: [{ i: n - 1, ppp: DL_PNG_PPP }] })) || {}).bitmaps?.[0] } catch (e) {}
  if (!b) { toast(t('downloads.pngError'), () => $('dlPng').click()); return }
  const c = document.createElement('canvas')
  c.width = b.bmp.width; c.height = b.bmp.height
  c.getContext('2d').drawImage(b.bmp, 0, 0)
  try { b.bmp.close() } catch (e) {}
  if (doc !== docId || epoch !== openN) return
  c.toBlob(blob => {
    if (!blob) { toast(t('downloads.pngError'), () => $('dlPng').click()); return }
    dlBlob(blob, slots.length > 1 ? filename.replace(/\.png$/, '-p' + n + '.png') : filename)
    if (slots.length > 1) toast(t('downloads.pngPage', { n, total: slots.length }))
  })
}
async function dlSvgClient() {
  if (!docId) return
  if (!typstReady()) { ensureTypst().catch(() => {}); toast(t('downloads.compilerLoading'), () => $('dlSvg').click()); return }
  const doc = docId, epoch = openN, name = dlName('.svg')
  try {
    const svg = await pvExport('svg')
    if (doc !== docId || epoch !== openN) return
    dlBlob(new Blob([svg], { type: 'image/svg+xml' }), name)
  } catch (e) { toast(t('downloads.svgError', { msg: e.message })) }
}
async function dlPdfClient() {
  if (!docId) return
  if (!typstReady()) { ensureTypst().catch(() => {}); toast(t('downloads.compilerLoading'), () => $('dlPdf').click()); return }
  const doc = docId, epoch = openN, name = dlName('.pdf')
  try {
    const pdf = await pvExport('pdf')
    if (doc !== docId || epoch !== openN) return
    dlBlob(new Blob([pdf], { type: 'application/pdf' }), name)
  } catch (e) { toast(t('downloads.pdfError', { msg: e.message })) }
}
const EXP_STD = [ // [group, [[value, label, hint]]]: values are the server's pdf_standard codes
  ['', [['none', 'downloads.stdNone', 'downloads.stdNoneHint']]],
  ['downloads.grpVersion', [['1.7', 'downloads.std17', 'downloads.std17Hint'], ['2.0', 'downloads.std20', 'downloads.std20Hint']]],
  ['downloads.grpArchive', [['a-1b', 'downloads.stdA1b', 'downloads.stdA1bHint'], ['a-2b', 'downloads.stdA2b', 'downloads.stdA2bHint'], ['a-3b', 'downloads.stdA3b', 'downloads.stdA3bHint'],
    ['a-2u', 'downloads.stdA2u', 'downloads.stdA2uHint'], ['a-3u', 'downloads.stdA3u', 'downloads.stdA3uHint']]],
  ['downloads.grpAccessible', [['ua-1', 'downloads.stdUa1', 'downloads.stdUa1Hint']]],
]
const EXP_PPI = [['', [['', 'downloads.ppiNone', 'downloads.ppiNoneHint'], ['72', 'downloads.ppi72', 'downloads.ppiServerHint'], ['144', 'downloads.ppi144', 'downloads.ppiServerHint'],
  ['200', 'downloads.ppi200', 'downloads.ppiServerHint'], ['300', 'downloads.ppi300', 'downloads.ppiServerHint']]]]
function expChoice(id, label, groups, value, onChange) { // listbox button: readable labels, a hint under it, no native menu
  const wrap = el('div', 'expChoice'), btn = el('button', 'expChoiceBtn'), list = el('div', 'expList'), hint = el('div', 'expHint')
  btn.type = 'button'; btn.id = id; btn.setAttribute('aria-haspopup', 'listbox'); btn.setAttribute('aria-expanded', 'false')
  list.id = id + 'List'; list.setAttribute('role', 'listbox'); list.setAttribute('aria-label', label); list.tabIndex = -1; list.hidden = true
  hint.id = id + 'Hint'; btn.setAttribute('aria-describedby', hint.id)
  const opts = []
  for (const [group, rows] of groups) {
    const box = group ? el('div', 'expGroup') : list
    if (group) { box.setAttribute('role', 'group'); const head = el('div', 'expGroupHead', t(group)); head.id = id + '-' + opts.length; box.setAttribute('aria-labelledby', head.id); box.append(head); list.append(box) }
    for (const [v, key, hintKey] of rows) {
      const o = el('div', 'expOpt', t(key)); o.setAttribute('role', 'option'); o.id = id + '-o' + opts.length; o.dataset.value = v
      o.onmousedown = e => e.preventDefault()
      o.onclick = () => { pick(v); shut(true) }
      box.append(o); opts.push({ v, key, hintKey, o })
    }
  }
  let cur = value, active = 0
  const pick = v => {
    cur = v
    const it = opts.find(x => x.v === v)
    btn.textContent = t(it.key); btn.dataset.value = v
    hint.textContent = t(it.hintKey)
    opts.forEach(x => x.o.setAttribute('aria-selected', String(x.v === v)))
    onChange(v)
  }
  const mark = i => { active = (i + opts.length) % opts.length; opts.forEach((x, j) => x.o.classList.toggle('on', j === active)); list.setAttribute('aria-activedescendant', opts[active].o.id); opts[active].o.scrollIntoView({ block: 'nearest' }) }
  const place = () => { // fixed: the popover scrolls and would clip a list inside it
    const r = btn.getBoundingClientRect(), top = r.bottom + 4
    list.style.left = r.left + 'px'; list.style.top = top + 'px'; list.style.width = Math.max(r.width, 240) + 'px'
    list.style.maxHeight = Math.max(160, Math.min(380, innerHeight - top - 12)) + 'px'
  }
  const open = () => { list.hidden = false; place(); btn.setAttribute('aria-expanded', 'true'); mark(opts.findIndex(x => x.v === cur)); list.focus() }
  const shut = refocus => { if (list.hidden) return; list.hidden = true; btn.setAttribute('aria-expanded', 'false'); if (refocus) btn.focus() }
  btn.onclick = () => list.hidden ? open() : shut(true)
  btn.onkeydown = e => { if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); open() } }
  list.onkeydown = e => {
    const k = e.key
    if (k === 'ArrowDown' || k === 'ArrowUp') { e.preventDefault(); mark(active + (k === 'ArrowDown' ? 1 : -1)) }
    else if (k === 'Home' || k === 'End') { e.preventDefault(); mark(k === 'Home' ? 0 : opts.length - 1) }
    else if (k === 'Enter' || k === ' ') { e.preventDefault(); pick(opts[active].v); shut(true) }
    else if (k === 'Tab') shut(false)
  }
  list.onblur = () => setTimeout(() => { if (!list.contains(document.activeElement)) shut(false) }, 0)
  list.closeChoice = () => shut(true)
  wrap.append(btn, list, hint)
  pick(value)
  return wrap
}
document.addEventListener('keydown', e => { // capture, before the global Escape: an open list closes alone, the popover stays
  const list = e.key === 'Escape' && document.activeElement?.closest?.('.expList')
  if (!list || list.hidden) return
  e.preventDefault(); e.stopImmediatePropagation(); list.closeChoice()
}, true)
function openExportDlg(fmt) { // compact popover under Export: server compile, client fallback on plain settings
  if (!docId) return
  const p = $('exportPop')
  if (!p) return
  hidePops(); closePop(true)
  p.replaceChildren()
  const top = el('div', 'sTop')
  top.appendChild(el('b', null, t('downloads.expTitle') + ' · ' + fmt.toUpperCase()))
  const close = icoBtn(null, ICO_X); close.type = 'button'; close.title = t('common.close'); close.setAttribute('aria-label', t('common.close'))
  const done = () => { p.style.display = 'none'; popTriggers('exportPop').forEach(x => x.setAttribute('aria-expanded', 'false')) }
  close.onclick = done
  top.appendChild(close)
  p.appendChild(top)
  let std = 'none', ppi = 0, pages = ''
  const lbFor = (key, id) => { const lb = el('label', null, t(key)); lb.htmlFor = id; p.appendChild(lb) }
  if (fmt === 'pdf') {
    lbFor('downloads.expStandard', 'expStd')
    p.appendChild(expChoice('expStd', t('downloads.expStandard'), EXP_STD, 'none', v => { std = v }))
  }
  if (fmt === 'png') {
    lbFor('downloads.expPpi', 'expPpi')
    p.appendChild(expChoice('expPpi', t('downloads.expPpi'), EXP_PPI, '', v => { ppi = +v || 0 }))
  }
  lbFor('downloads.expPages', 'expPages')
  const pg = document.createElement('input')
  pg.id = 'expPages'
  pg.type = 'text'; pg.placeholder = t('downloads.expPagesPh'); pg.setAttribute('aria-label', t('downloads.expPages')); pg.maxLength = 40
  pg.oninput = () => { pages = pg.value.trim() }
  p.appendChild(pg)
  const err = el('div', 'expErr'); err.id = 'expErr'; err.setAttribute('role', 'alert'); err.hidden = true
  pg.setAttribute('aria-describedby', err.id)
  p.appendChild(err)
  const act = el('div', 'expAct')
  const yes = el('button', 'primary', t('downloads.expGo')); yes.type = 'button'
  const fallback = { pdf: dlPdfClient, png: dlPngClient, svg: dlSvgClient }[fmt]
  yes.onclick = async () => {
    const bad = expPagesError(pages, pvSlots.filter(s => s.isConnected).length)
    err.textContent = bad; err.hidden = !bad; pg.setAttribute('aria-invalid', String(!!bad))
    if (bad) { pg.focus(); return }
    if ((fmt !== 'pdf' || std === 'none') && !ppi && !pages) { done(); fallback(); return } // plain: instant client path, no server round-trip
    yes.disabled = true
    try {
      await expServer(fmt, { std, pages, ppi })
      done()
    } catch (e) {
      const raw = e.message || ''
      const noCli = /typst CLI missing/i.test(raw) // dev without Docker: options need the server CLI
      toast(noCli ? t('downloads.expServerNoCli') : t('downloads.expServerFail', { msg: raw }), () => yes.onclick())
      yes.disabled = false
    }
  }
  pg.onkeydown = e => { if (e.key === 'Enter') yes.onclick() }
  act.append(yes)
  p.appendChild(act)
  p.style.display = ''
  anchorPop(p, $('exportBtn'), 'right')
  p.tabIndex = -1
  setTimeout(() => p.focus({ preventScroll: true }), 10)
}
$('dlPng').onclick = e => { e?.stopPropagation?.(); openExportDlg('png') }
$('dlSvg').onclick = e => { e?.stopPropagation?.(); openExportDlg('svg') }
$('dlTyp').onclick = () => {
  if (!tabHost() && !tplName) return
  if (tabHost() && activeFile && !TEXT_EXT.test(activeFile)) {
    const session = window.changeSession, proposed = session?.files.get(sessionKey(sessionCurrent()))
    if (proposed) {
      const bytes = sessionBytes(proposed, session.original)
      if (bytes == null) { toast(t('packages.fileAbsent')); return }
      dlBlob(new Blob([bytes]), !session.original && proposed.action === 'rename' ? proposed.target : activeFile); return
    }
    const a = document.createElement('a'); a.href = fileUrl(activeFile); a.download = activeFile.split('/').pop(); a.click(); return
  }
  dlBlob(new Blob([getT()], { type: 'text/plain;charset=utf-8' }), (tplName || (activeFile ? tabName(activeFile) : dlName('.typ'))))
}
$('dlPdf').onclick = e => { e?.stopPropagation?.(); openExportDlg('pdf') }
setInterval(() => { // heals sets without input event (extensions, autofill): textarea -> Y.Text
  if (docId && ytext && docRole !== 'reviewer' && !activeFile && !window.suggestionDraft && !window.changeSession && getT() !== shadow) {
  pushLocal(); queueRender(); queueSave()
  }
}, SAVE_MS)

$('dlZip').onclick = async () => {
  if (!tabHost() || tplName) return
  try {
    if (!docProject) { if (await flushTab() && await flushTpl()) await expServer('zip', {}); return }
    await downloadProjectZip(projects.find(p => p.id === docProject) || { id: docProject, title: '' })
  } catch (e) { toast(e.message) }
}
