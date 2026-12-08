// --- Document formatter: typstyle WASM (self-hosted, lazy) + optional format on save ---
const TYPSTYLE_WASM_URL = '@@typstyle-wasm@@'
const TYPSTYLE_GLUE_URL = '@@typstyle-glue@@'
let fmtLoading = null
async function fmtLoad() { // glue as ESM (no imports of its own), wasm instantiated by hand (bundler target needs no bundler this way)
  if (!fmtLoading) fmtLoading = (async () => {
    const bg = await import(TYPSTYLE_GLUE_URL)
    const res = await fetch(TYPSTYLE_WASM_URL)
    if (!res.ok) throw new Error('HTTP ' + res.status)
    const { instance } = await WebAssembly.instantiate(await res.arrayBuffer(), { './typstyle_wasm_bg.js': bg })
    bg.__wbg_set_wasm(instance.exports)
    return bg
  })().catch(e => { fmtLoading = null; throw e })
  return fmtLoading
}
const fmtEditable = () => (docId || tplName) && /\.(typ|json)$/i.test(tplName || tabName(activeFile)) && cm.state.facet(EditorView.editable)
async function formatDoc(quiet) { // whole doc, one undo step; never throws (save path must survive a dead formatter)
  if (!fmtEditable()) return false
  const cur = getT(), doc = docId, tpl = tplName, key = activeFile, epoch = openN
  if (!cur.trim()) return false // blank stays blank (typstyle would add a newline)
  if (/\.json$/i.test(tplName || tabName(activeFile))) {
    try { const out = JSON.stringify(JSON.parse(cur), null, 2) + '\n'; if (out !== cur) cm.dispatch({ changes: minimalChanges(cur, out), userEvent: 'input' }); return true } catch (e) { toast(t('editor.formatFail', { msg: e.message })); return false }
  }
  let bg
  try { bg = await fmtLoad() } catch (e) { if (!quiet) toast(t('editor.formatFail', { msg: e.message })); return false }
  if (doc !== docId || tpl !== tplName || key !== activeFile || epoch !== openN || cur !== getT() || !fmtEditable()) return false
  let out
  try { out = bg.format(cur, {}) } catch (e) { if (!quiet) toast(t('editor.formatFail', { msg: e.message })); return false }
  if (out === cur) { if (!quiet) toast(t('editor.formatClean')); return true }
  cm.dispatch({ changes: minimalChanges(cur, out), userEvent: 'input' })
  cm.focus()
  if (!quiet) toast(t('editor.formatDone'))
  return true
}
const fmtSaveOn = () => { try { return localStorage.getItem('typst_fmt_save') === '1' } catch (e) { return false } }
function formatSettingsSec() { // settings group section: format on save (toolbar keeps the once-button only)
  const sec = document.createElement('div'); sec.className = 'sec'
  const row = document.createElement('div'); row.className = 'row settingRow'
  const cb = document.createElement('input'); cb.type = 'checkbox'; cb.id = 'fmtSave'; cb.className = 'settingSwitch'; cb.setAttribute('role', 'switch')
  cb.checked = fmtSaveOn()
  cb.setAttribute('aria-label', t('editor.formatSave')); cb.title = t('editor.formatSaveT')
  cb.onchange = () => { try { localStorage.setItem('typst_fmt_save', cb.checked ? '1' : '0') } catch (e) {} }
  const lab = document.createElement('label'); lab.textContent = t('editor.formatSave'); lab.setAttribute('for', 'fmtSave')
  lab.title = t('editor.formatSaveT')
  row.append(lab, cb)
  sec.appendChild(row)
  return sec
}
{
  const tools = $('tools')
  const fb = document.createElement('button')
  fb.id = 'fmtDoc'
  fb.setAttribute('aria-label', t('editor.formatDoc')); fb.title = t('editor.formatDocT')
  fb.dataset.i18nAria = 'editor.formatDoc'; fb.dataset.i18nTitle = 'editor.formatDocT'
  fb.innerHTML = '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M2.5 4h11M5.5 8h8M2.5 12h11"/></svg>'
  fb.onclick = () => formatDoc(false)
  tools.querySelector('.fmt.last').append(fb)
  window.paintFileExtras?.()
  const sync = () => { fb.disabled = !fmtEditable() }
  new MutationObserver(sync).observe(cm.contentDOM, { attributes: true, attributeFilter: ['contenteditable'] })
  new MutationObserver(sync).observe($('title'), { childList: true })
  new MutationObserver(sync).observe($('tabs'), { childList: true })
  sync()
}
{
  const inner = saveNow // format on save: format first, then the regular save (failure still saves unformatted)
  saveNow = async (force, auto) => {
    const doc = docId, tpl = tplName, key = activeFile, epoch = openN
    if (fmtSaveOn() && docId && !tplName && !activeFile && docRole !== 'reviewer' && !openedTrashed && !window.suggestionDraft && !window.changeSession) {
      try { await formatDoc(true) } catch (e) {}
    }
    if (doc !== docId || tpl !== tplName || key !== activeFile || epoch !== openN) return false
    return inner(force, auto) // forward the quiet flag: autosave errors stay toast-free
  }
}
