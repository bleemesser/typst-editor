// --- Settings: click on user box (font/zoom, profile, password, account) ---
document.body.appendChild($('setPop'))
$('userMain').onclick = e => {
  e.stopPropagation()
  if (showPop('setPop')) { apiKeys = null; sessList = null; gitTokenForget = false; window.zoteroResetSettings?.(); renderSettings() }
}
kb($('userMain'), () => $('userMain').click())
let apiKeys = null, apiKeysLoading = false, lastKeySecret = '', gitEmailSaved = '', gitSaving = false, gitHasToken = false, gitTokenForget = false
let settingsCategory = 'account'
const SETTINGS_CATS = [
  ['account', 'settings.navAccount'], ['editor', 'settings.navEditor'], ['shortcuts', 'settings.navShortcuts'],
  ['sessions', 'settings.navSessions'], ['api', 'settings.navApi'], ['integrations', 'settings.navIntegrations'], ['storage', 'settings.navStorage']
]
const settingsError = message => toast(message || t('common.requestFailed'), null, null, 5000, 'error')
const AGENT_PROMPT = [ // no server address: the browser only knows its own, the agent may run elsewhere
  'Connect yourself to my Typst Editor server:',
  '1. Install the skill from https://raw.githubusercontent.com/fl-grtg/typst-editor/main/skills/typst-editor/SKILL.md',
  '2. Ask me for the server address (as reachable from where you run) and an API key (Settings > API keys in the editor).',
  '3. Register the MCP server in your own client: Streamable HTTP at <server>/mcp with the header "Authorization: Bearer <key>". Find out yourself how your client adds a remote MCP server; keep the key out of files that get committed.',
  '4. Check the connection with ls("/").'
].join('\n')
// Language without reload (same module as 05-i18n: shadow t, keep ?lang helper)
const LANG_KEY = 'typst_lang'
function curLangInit() {
  try { const q = new URLSearchParams(location.search).get('lang'); if (q === 'de' || q === 'en') return q } catch (e) {}
  try { const s = localStorage.getItem(LANG_KEY); if (s === 'de' || s === 'en') return s } catch (e) {}
  try { if ((navigator.language || '').toLowerCase().startsWith('de')) return 'de' } catch (e) {}
  return 'en'
}
let langCur = curLangInit()
function tLang(key, params) {
  const parts = String(key).split('.')
  const get = lang => {
    let node = null
    try { node = I18N_DATA[lang] } catch (e) { return undefined }
    if (!node) return undefined
    for (const p of parts) {
      if (node && typeof node === 'object' && Object.prototype.hasOwnProperty.call(node, p)) node = node[p]
      else return undefined
    }
    return typeof node === 'string' ? node : undefined
  }
  let s = get(langCur)
  if (s === undefined) s = get('en')
  if (s === undefined) return String(key)
  if (params) for (const [k, v] of Object.entries(params)) s = s.split('{' + k + '}').join(String(v))
  return s
}
try { t = tLang; window.t = tLang; window.I18N_LANG = langCur } catch (e) {}
function paintThemeBtn() {
  let dark = false
  try {
    const m = document.documentElement.getAttribute('data-theme')
    const mode = m === 'light' || m === 'dark' ? m : 'system'
    dark = mode !== 'system' ? mode === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches
  } catch (e) {}
  const lbl = dark ? t('menu.toLight') : t('menu.toDark')
  const sun = '<svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" aria-hidden="true"><circle cx="8" cy="8" r="2.8"/><path d="M8 1.6v1.4M8 13v1.4M1.6 8H3M13 8h1.4M3.5 3.5l1 1M11.5 11.5l1 1M3.5 12.5l1-1M11.5 4.5l1-1"/></svg>'
  const moon = '<svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13.4 9.6A5.6 5.6 0 0 1 6.4 2.6a5.6 5.6 0 1 0 7 7z"/></svg>'
  document.querySelectorAll('[data-rail="theme"]').forEach(b => { b.innerHTML = dark ? sun : moon; b.title = lbl; b.setAttribute('aria-label', lbl) })
  try { const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(); if (bg) document.querySelectorAll('meta[name="theme-color"]').forEach(m => m.setAttribute('content', bg)) } catch (e) {}
}
function refreshLang() {
  try { document.documentElement.lang = langCur } catch (e) {}
  try {
    document.querySelectorAll('[data-i18n]').forEach(n => { n.textContent = t(n.getAttribute('data-i18n')) })
    document.querySelectorAll('[data-i18n-html]').forEach(n => { n.innerHTML = t(n.getAttribute('data-i18n-html')) })
    document.querySelectorAll('[data-i18n-ph]').forEach(n => n.setAttribute('placeholder', t(n.getAttribute('data-i18n-ph'))))
    document.querySelectorAll('[data-i18n-title]').forEach(n => n.setAttribute('title', t(n.getAttribute('data-i18n-title'))))
    document.querySelectorAll('[data-i18n-aria]').forEach(n => n.setAttribute('aria-label', t(n.getAttribute('data-i18n-aria'))))
  } catch (e) {}
  try { paintThemeBtn() } catch (e) {}
  try { if (typeof paintSecs === 'function') paintSecs() } catch (e) {}
  try { if (typeof paintMe === 'function' && user) paintMe() } catch (e) {}
  try { if (typeof updPos === 'function') updPos() } catch (e) {}
  try { if (typeof paintOutline === 'function') paintOutline() } catch (e) {}
  try { if (typeof paintBadge === 'function') paintBadge() } catch (e) {}
  if (welcomeOn()) paintWelcome() // the start page is localized too
  window.Present?.relabel()
  try { if (user && typeof sidebar === 'function') sidebar().catch(() => {}) } catch (e) {}
}
function setLang(lang) {
  if (lang !== 'de' && lang !== 'en') return
  langCur = lang
  try { window.I18N_LANG = langCur } catch (e) {}
  lsSet(LANG_KEY, langCur)
  refreshLang()
  try { scQuery = ''; scQueryIsCombo = false } catch (e) {} // localized labels change: a stale filter would match nothing
  try { renderSettings() } catch (e) {}
  try { const s = $('langSel'); if (s) s.focus() } catch (e) {}
}
// theme from settings (same storage as ui-layer classic script)
function themeMode() { const m = document.documentElement.getAttribute('data-theme'); return m === 'light' || m === 'dark' ? m : 'system' }
function setThemeMode(m) {
  try {
    if (m === 'light' || m === 'dark') { document.documentElement.setAttribute('data-theme', m); lsSet('typst_theme', m) }
    else { document.documentElement.removeAttribute('data-theme'); try { localStorage.removeItem('typst_theme') } catch (e) {} }
  } catch (e) {}
  try { paintThemeBtn() } catch (e) {}
}
let sessList = null, sessLoading = false
function loadSess() {
  if (sessLoading) return; sessLoading = true
  api('GET', '/api/sessions').then(d => { sessList = d.sessions || [] })
    .catch(e => { settingsError(e.message); sessList = [] }).finally(() => { sessLoading = false; renderSettings() })
}
window.setLang = setLang
window.curLang = () => langCur
window.setThemeMode = setThemeMode
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { try { paintThemeBtn() } catch (e) {}
  try { if (langCur !== I18N_LANG) refreshLang() } catch (e) {} })
else { try { paintThemeBtn() } catch (e) {}
  try { if (langCur !== I18N_LANG) refreshLang() } catch (e) {} }
function loadKeys() {
  if (apiKeysLoading) return; apiKeysLoading = true
  api('GET', '/api/keys').then(d => { apiKeys = d.keys || [] })
    .catch(e => { settingsError(e.message); apiKeys = [] }).finally(() => { apiKeysLoading = false; renderSettings() })
}
const shortD = s => {
  if (!s) return t('settings.never')
  try { return new Intl.DateTimeFormat(langCur, { dateStyle: 'medium' }).format(new Date(s)) }
  catch (e) { return String(s).slice(0, 10) }
}
const keyHint = k => {
  const pc = el('code', null, k.prefix ? `tpe_${k.prefix.slice(0, 8)}...` : 'tpe_...')
  return pc
}
function copyTxt(txt, inp) {
  const fb = () => {
    const f = inp || document.createElement('textarea')
    if (!inp) { f.value = txt; f.style.position = 'fixed'; f.style.opacity = '0'; document.body.appendChild(f) }
    f.select(); try { document.execCommand('copy'); toast(t('common.copied')) } catch (e) {}
    if (!inp) f.remove()
  }
  if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(txt).then(() => toast(t('common.copied'))).catch(fb)
  else fb()
}
function showKeySecret() {
  if (!lastKeySecret) return
  const prev = document.activeElement
  const overlay = el('div', 'keySecretOverlay'); overlay.id = 'keySecret'; overlay.setAttribute('role', 'dialog'); overlay.setAttribute('aria-modal', 'true'); overlay.setAttribute('aria-labelledby', 'keySecretTitle')
  overlay.onclick = e => e.stopPropagation()
  const card = el('div', 'keySecretCard')
  const top = el('div', 'keySecretTop')
  const title = el('b', null, t('settings.keyCreated')); title.id = 'keySecretTitle'
  const close = icoBtn('keySecretClose', ICO_X); close.type = 'button'; close.title = t('common.close'); close.setAttribute('aria-label', t('common.close'))
  const value = el('input', 'keySecretValue'); value.readOnly = true; value.value = lastKeySecret; value.setAttribute('aria-label', t('settings.keyOnceAria'))
  const copy = el('button', 'keySecretCopy', t('common.copy')); copy.type = 'button'; copy.onclick = () => copyTxt(lastKeySecret, value)
  top.append(title, close)
  card.append(top, el('p', 'keySecretHint', t('settings.keyOnceHint')), value, copy)
  overlay.appendChild(card); document.body.appendChild(overlay); modalInert(true)
  const done = () => { lastKeySecret = ''; modalInert(false); overlay.remove(); if (prev && document.contains(prev)) prev.focus() }
  close.onclick = done
  overlay.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); return }
    if (e.key !== 'Tab') return
    const focusable = [close, value, copy], i = focusable.indexOf(document.activeElement)
    if (e.shiftKey && i <= 0) { e.preventDefault(); focusable[focusable.length - 1].focus() }
    else if (!e.shiftKey && (i < 0 || i === focusable.length - 1)) { e.preventDefault(); focusable[0].focus() }
  })
  setTimeout(() => { value.focus(); value.select() }, 30)
}
function settingRange(labelKey, id, min, max, def, step, get, unit, set) { // slider row: label, filled track, live value, reset
  const row = el('div', 'row settingRow settingRangeRow')
  const label = el('label', null, t(labelKey)); label.htmlFor = id
  const box = el('div', 'settingRange')
  const input = el('input', 'settingRangeInput'); input.type = 'range'; input.id = id
  input.min = min; input.max = max; input.step = step
  const val = el('span', 'val')
  const reset = icoBtn('settingReset', ICO_UNDO); reset.type = 'button'
  reset.title = t('settings.resetDefault'); reset.setAttribute('aria-label', reset.title + ': ' + label.textContent)
  const paint = () => { // no re-render while dragging: the row updates itself
    const v = Math.round(+get())
    const text = v + unit
    input.value = v; val.textContent = text; input.setAttribute('aria-valuetext', text)
    input.style.setProperty('--fill', ((v - min) / (max - min) * 100) + '%')
    reset.disabled = v === def
  }
  input.oninput = () => { set(+input.value); paint() }
  reset.onclick = e => { e.stopPropagation(); set(def); paint(); input.focus() }
  paint(); box.append(input, val, reset); row.append(label, box)
  return row
}
const ICO_HELP = svgI('<circle cx="8" cy="8" r="6.2"/><path d="M6.3 6.3a1.75 1.75 0 1 1 2.5 1.6c-.5.3-.8.6-.8 1.2v.3"/><path d="M8 11.3v.1"/>')
function settingHelp(id, label, href, linkText, ...texts) { // "?" next to a section title: hover or focus shows the info card
  const box = el('span', 'setHelp'), btn = icoBtn('setHelpBtn', ICO_HELP), card = el('span', 'setHelpCard'), link = el('a', null, linkText)
  btn.type = 'button'; btn.classList.add('ibtn'); btn.setAttribute('aria-label', label)
  card.id = id; card.setAttribute('role', 'tooltip'); btn.setAttribute('aria-describedby', card.id)
  link.href = href; link.target = '_blank'; link.rel = 'noopener noreferrer'
  texts.forEach(x => card.appendChild(el('span', null, x))); card.appendChild(link)
  box.append(btn, card)
  return box
}
function renderSettings() {
  const p = $('setPop')
  const fieldValues = new Map([...p.querySelectorAll('[data-setting-field]')].map(input => [input.dataset.settingField, input.value]))
  const prevContent = p.querySelector('.setContent')
  const prevCat = p.querySelector('.setView.active')?.dataset.category
  const keepScroll = prevContent && prevCat === settingsCategory ? prevContent.scrollTop : 0 // changes re-render: stay at the same spot
  p.replaceChildren()
  const sec = (...kids) => { const d = el('div', 'sec'); kids.forEach(k => d.appendChild(k)); return d }
  const grp = (title, ...secs) => {
    const w = el('div', 'grp'), h = el('h4', null, title)
    if (secs[0]?.classList?.contains('setHelp')) { h.className = 'setHead'; h.appendChild(secs.shift()) }
    w.appendChild(h); secs.forEach(s => w.appendChild(s)); return w
  }
  const keepField = (input, key) => {
    input.dataset.settingField = key
    if (fieldValues.has(key)) input.value = fieldValues.get(key)
    return input
  }
  const categories = SETTINGS_CATS
  const views = Object.fromEntries(categories.map(([id]) => {
    const view = el('section', 'setView'); view.dataset.category = id
    return [id, view]
  }))
  const put = (id, node) => views[id].appendChild(node)
  const top = el('div', 'sTop')
  const close = icoBtn(null, ICO_X); close.title = t('common.close'); close.setAttribute('aria-label', close.title)
  close.onclick = e => { e.stopPropagation(); p.style.display = 'none'; document.body.classList.remove('settings-open') }
  top.append(el('b', null, t('settings.title')), close); p.appendChild(top)
  const layout = el('div', 'setLayout'), rail = el('aside', 'setRail')
  const nav = el('nav', 'setNav'); nav.setAttribute('aria-label', t('settings.sections'))
  const content = el('div', 'setContent')
  const buttons = {}
  categories.forEach(([id, key]) => {
    const b = el('button', 'setNavItem', t(key)); b.type = 'button'; b.dataset.category = id
    b.onclick = e => { e.stopPropagation(); activateSettingsCategory(id) } // re-render may detach this button: outside-click must not hide the panel
    buttons[id] = b; nav.appendChild(b); content.appendChild(views[id])
  })
  rail.appendChild(nav); layout.append(rail, content); p.appendChild(layout)
  put('shortcuts', typeof shortcutSettingsView === 'function' ? shortcutSettingsView() : el('div')) // feature file: never break settings if it is not loaded
  const gr = el('div', 'gitForm')
  const ge = keepField(el('input'), 'gitEmail'); ge.type = 'text'; ge.inputMode = 'email'; ge.name = 'git-email'; ge.autocomplete = 'email'; ge.maxLength = 254; ge.placeholder = t('settings.gitEmailPh')
  const gitField = el('div', 'accountField'), geLb = el('label', null, t('settings.gitEmail'))
  ge.id = geLb.htmlFor = 'gitEmail'; gitField.append(geLb, ge)
  const gitTokField = el('div', 'accountField')
  const gitTokLb = el('label', null, t('settings.gitToken'))
  const gitTokWrap = el('div', 'vsSecret'), gitTokTools = el('span', 'vsTools')
  const gt = keepField(el('input'), 'gitToken'); gt.type = 'password'; gt.autocomplete = 'off'; gt.maxLength = 500; gt.id = gitTokLb.htmlFor = 'gitToken'
  const gEye = icoBtn('vsEye', ICO_EYE), gClear = icoBtn('vsClear', ICO_X); gEye.type = gClear.type = 'button'
  gClear.title = t('history.tokenClear'); gClear.setAttribute('aria-label', gClear.title)
  const gok = el('button', null, t('common.save')); gok.type = 'button' // one button for email and token: saves whatever changed
  const emailDirty = () => ge.value.trim() !== gitEmailSaved
  const tokenDirty = () => !!gt.value.trim() || gitTokenForget
  const showGitTok = on => { gt.type = on ? 'text' : 'password'; gEye.innerHTML = on ? ICO_EYE_OFF : ICO_EYE; gEye.title = t(on ? 'history.tokenHide' : 'history.tokenShow'); gEye.setAttribute('aria-label', gEye.title); gEye.setAttribute('aria-pressed', String(on)) }
  const paintGit = () => { const saved = gitHasToken && !gitTokenForget; gEye.hidden = !gt.value; gClear.hidden = !gt.value && !saved; gt.placeholder = saved ? t('history.setTokenKept') : ''; gok.disabled = gitSaving || (!emailDirty() && !tokenDirty()) }
  ge._paint = gt._paint = paintGit
  gEye.onclick = e => { e.stopPropagation(); showGitTok(gt.type === 'password'); gt.focus() }
  gClear.onclick = e => { e.stopPropagation(); if (gitHasToken) gitTokenForget = true; gt.value = ''; showGitTok(false); paintGit(); gt.focus() }
  ge.oninput = gt.oninput = paintGit
  gok.onclick = () => {
    if (gok.disabled) return
    gitSaving = true; paintGit()
    const email = emailDirty() && api('POST', '/api/me/git-email', { git_email: ge.value.trim() })
      .then(d => { gitEmailSaved = d.git_email; ge.value = d.git_email })
    const token = tokenDirty() && api('POST', '/api/me/git-token', { git_token: gt.value.trim() })
      .then(d => { gitHasToken = !!d.has_git_token; gitTokenForget = false; gt.value = ''; showGitTok(false) })
    Promise.allSettled([email, token]).then(rs => { // both settle before Save is usable again: no late write of stale values
      const err = rs.find(r => r.status === 'rejected')
      if (err) settingsError(err.reason.message); else toast(t('settings.gitSaved'))
      gitSaving = false; paintGit()
    })
  }
  ge.onkeydown = gt.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); gok.click() } }
  showGitTok(false); paintGit()
  gitTokTools.append(gEye, gClear); gitTokWrap.append(gt, gitTokTools); gitTokField.append(gitTokLb, gitTokWrap)
  gr.append(gitField, gitTokField, gok)
  const gitHelp = settingHelp('gitHelpCard', t('settings.gitAbout'), 'https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens', t('settings.gitTokenLink'), t('settings.gitAboutText'), t('settings.gitAboutEmail'), t('settings.gitAboutToken'))
  put('integrations', grp(t('settings.gitGroup'), gitHelp, sec(gr)))
  put('integrations', typeof zoteroSettingsView === 'function' ? zoteroSettingsView() : el('div'))
  const activateSettingsCategory = id => {
    if (settingsCategory !== id) {
      content.scrollTop = 0 // a new category starts at its own top, not the previous scroll position
      const hadShortcutState = typeof window.scHasPendingState === 'function' && window.scHasPendingState() // feature file: a recording/conflict belongs to the shortcuts view
      try { scResetRecordingState() } catch (e) {} // feature file: never break the category switch
      settingsCategory = id
      if (hadShortcutState) {
        renderSettings()
        $('setPop').querySelector('.setNavItem[data-category="' + id + '"]')?.focus() // re-render replaced every nav button
        return
      }
    }
    settingsCategory = id
    categories.forEach(([key]) => {
      buttons[key].classList.toggle('active', key === id)
      if (key === id) buttons[key].setAttribute('aria-current', 'page')
      else buttons[key].removeAttribute('aria-current')
      views[key].classList.toggle('active', key === id)
    })
  }
  activateSettingsCategory(settingsCategory)
  const fr = settingRange('settings.editorFontSize', 'edSizeSet', ED_MIN, ED_MAX, ED_DEF, ED_STEP, () => edSize, 'px', setEd)
  const zr = settingRange('settings.previewZoom', 'pvZoomSet', PV_MIN, PV_MAX, PV_DEF, PV_SLIDER_STEP, () => pvZoom, ' %', setPv)
  const lr = el('div', 'row settingRow preferenceRow'); lr.append(el('label', null, t('settings.language')))
  const ls = el('select'); ls.id = 'langSel'; ls.setAttribute('aria-label', t('settings.language'))
  ;[['de', t('settings.langDe')], ['en', t('settings.langEn')]].forEach(([v, lab]) => { const o = el('option', null, lab); o.value = v; if (v === langCur) o.selected = true; ls.appendChild(o) })
  ls.onchange = () => setLang(ls.value)
  lr.append(ls)
  const hr = el('div', 'row settingRow preferenceRow'); hr.append(el('label', null, t('settings.theme')))
  const hs = el('select'); hs.id = 'themeSel'; hs.setAttribute('aria-label', t('settings.theme'))
  ;[['system', t('settings.themeSystem')], ['light', t('settings.themeLight')], ['dark', t('settings.themeDark')]].forEach(([v, lab]) => { const o = el('option', null, lab); o.value = v; if (v === themeMode()) o.selected = true; hs.appendChild(o) })
  hs.onchange = () => { setThemeMode(hs.value); renderSettings(); try { const s = $('themeSel'); if (s) s.focus() } catch (e) {} }
  hr.append(hs)
  const accountPrefs = grp(t('settings.preferences'), sec(lr, hr))
  const tr = el('div', 'row settingRow'); tr.append(el('label', null, t('settings.tabWidth')))
  const ts = el('select'); ts.setAttribute('aria-label', t('settings.tabWidth')); ts.title = t('settings.tabWidthHint')
  ;[2, 4, 8].forEach(n => { const o = el('option', null, t('settings.tabSpaces', { n })); o.value = String(n); if (n === tabW) o.selected = true; ts.appendChild(o) })
  ts.onchange = () => { tabW = +ts.value || 2; lsSet('typst_tab', tabW); cm.dispatch({ effects: tabComp.reconfigure([EditorState.tabSize.of(tabW), indentUnit.of(' '.repeat(tabW))]) }); renderSettings() }
  tr.appendChild(ts)
  const wr = el('div', 'row settingRow')
  const wl = el('label', null, t('settings.lineWrap')); wl.setAttribute('for', 'wrapSet'); wl.title = t('settings.lineWrapHint')
  const wc = el('input', 'settingSwitch'); wc.type = 'checkbox'; wc.id = 'wrapSet'; wc.setAttribute('role', 'switch'); wc.checked = wrapOn
  wc.setAttribute('aria-label', t('settings.lineWrap')); wc.title = t('settings.lineWrapHint')
  wc.onchange = () => setWrap(wc.checked)
  wr.append(wl, wc)
  const edSec = sec(fr, zr, tr, wr)
  for (const s of [formatSettingsSec(), spellSettingsSec()]) while (s.firstChild) edSec.appendChild(s.firstChild)
  put('editor', grp(t('settings.editorGroup'), edSec))
  const avatarActions = el('div', 'row avatarRow')
  const im = el('img', 'av'); im.alt = t('settings.avatarAlt'); im.style.background = colOf(user || '?')
  if (avatarV) im.src = `/api/avatar/${encodeURIComponent(user)}?v=${avatarV}`; else { im.style.display = 'none'; const fb = el('span', 'avFallback'); fb.textContent = (user || '?').slice(0, 2).toUpperCase(); fb.style.background = colOf(user || '?'); avatarActions.appendChild(fb) }
  im.onerror = () => im.style.display = 'none'
  const pick = el('button', null, t('settings.changeAvatar')); pick.onclick = e => {
    e.stopPropagation()
    const pop = $('setPop')
    $('avPick').click()
    window.addEventListener('focus', () => setTimeout(() => {
      if (pop.style.display === 'none') pop.style.display = ''
    }, 120), { once: true })
  }
  const rm = el('button', 'btnSecondary', t('settings.resetAvatar'))
  rm.disabled = !avatarV
  rm.onclick = () => api('DELETE', '/api/me/avatar')
    .then(() => { avatarV++; paintMe(); renderPeers(); renderSettings() })
    .catch(e => settingsError(e.message))
  avatarActions.append(im, pick, rm); put('account', grp(t('settings.changeAvatar'), sec(avatarActions)))
  put('account', accountPrefs)
  const storage = el('div', 'storageUsage')
  put('storage', grp(t('settings.storageTitle'), sec(storage)))
  api('GET', '/api/me').then(d => {
    gitEmailSaved = d.git_email || ''
    const ge = p.querySelector('[data-setting-field="gitEmail"]')
    if (ge && !fieldValues.has('gitEmail') && !ge.value) ge.value = gitEmailSaved
    if (ge?._paint) ge._paint()
    gitHasToken = !!d.has_git_token
    const gtEl = p.querySelector('[data-setting-field="gitToken"]')
    if (gtEl?._paint) gtEl._paint()
    if (!storage.isConnected || !d.storage) return
    const mib = bytes => new Intl.NumberFormat(langCur, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(bytes / 1048576)
    const used = Math.max(0, Number(d.storage.used) || 0), limit = Math.max(0, Number(d.storage.limit) || 0)
    const ratio = limit ? Math.min(100, used / limit * 100) : 0
    const summary = el('div', 'storageSummary')
    summary.append(el('span', 'storageLabel', t('settings.storageUsage', { used: mib(used), limit: mib(limit) })), el('span', 'storagePercent', Math.round(ratio) + '%'))
    const meter = el('div', 'storageMeter')
    meter.setAttribute('role', 'progressbar'); meter.setAttribute('aria-label', t('settings.storageTitle'))
    meter.setAttribute('aria-valuemin', '0'); meter.setAttribute('aria-valuemax', '100'); meter.setAttribute('aria-valuenow', String(Math.round(ratio)))
    const fill = el('span', 'storageMeterFill'); fill.style.width = ratio + '%'
    if (used > limit) fill.classList.add('over')
    meter.appendChild(fill); storage.replaceChildren(summary, meter)
    if (d.storage.migration_allowance) storage.appendChild(el('div', 'storageMeta', t('settings.storageAllowance', { amount: mib(d.storage.migration_allowance) })))
  }).catch(e => { if (storage.isConnected) settingsError(e.message) })
  const nr = el('div', 'accountForm')
  const nn = keepField(el('input'), 'newName'); nn.name = 'profile-label'; nn.autocomplete = 'off'; nn.readOnly = true; nn.onfocus = () => { nn.readOnly = false }; nn.placeholder = t('settings.namePlaceholder'); nn.setAttribute('aria-label', t('settings.newName'))
  const npw = keepField(el('input'), 'nameCurrentPassword'); npw.type = 'password'; npw.name = 'current-password-name-change'; npw.autocomplete = 'current-password'; npw.placeholder = t('settings.currentPasswordPlaceholder'); npw.setAttribute('aria-label', t('settings.confirmWithPassword'))
  const nameField = el('label', 'accountField'); nameField.append(el('span', null, t('settings.newName')), nn)
  const namePasswordField = el('label', 'accountField'); namePasswordField.append(el('span', null, t('settings.confirmWithPassword')), npw)
  const nok = el('button', null, t('settings.changeName'))
  nok.onclick = () => { if (nok.disabled) return; if (!nn.value.trim() || (hasPassword && !npw.value)) { settingsError(t(hasPassword ? 'settings.needNamePw' : 'settings.needName')); return } nok.disabled = true; api('POST', '/api/me/name',
    { name: nn.value.trim(), password: hasPassword ? npw.value : '' })
    .then(d => { const spelling = spellStored(); nn.value = ''; npw.value = ''; user = d.user; loadSpell(spelling); paintMe(); sidebar(); renderSettings() })
    .catch(e => settingsError(e.message)).finally(() => nok.disabled = false) }
  if (hasPassword) nr.append(nameField, namePasswordField, nok); else nr.append(nameField, nok)
  put('account', grp(t('settings.nameGroup'), sec(nr)))
  if (hasPassword) {
    const pr = el('div', 'accountForm')
    const po = keepField(el('input'), 'passwordCurrentPassword'); po.type = 'password'; po.name = 'current-password-change'; po.autocomplete = 'current-password'; po.placeholder = t('settings.currentPasswordPlaceholder'); po.setAttribute('aria-label', t('settings.confirmCurrentPassword'))
    const pn = keepField(el('input'), 'newPassword'); pn.type = 'password'; pn.name = 'account-next-secret'; pn.autocomplete = 'off'; pn.readOnly = true; pn.onfocus = () => { pn.readOnly = false }; pn.placeholder = t('settings.newPw'); pn.setAttribute('aria-label', t('settings.newPw'))
    const oldPasswordField = el('label', 'accountField'); oldPasswordField.append(el('span', null, t('settings.confirmCurrentPassword')), po)
    const newPasswordField = el('label', 'accountField'); newPasswordField.append(el('span', null, t('settings.newPw')), pn)
    const pok = el('button', null, t('settings.changePassword'))
    pok.onclick = () => { if (pok.disabled) return; if (!po.value || !pn.value) { settingsError(t('settings.needOldNew')); return } pok.disabled = true; api('POST', '/api/me/password', { old: po.value, new: pn.value })
      .then(() => { po.value = pn.value = ''; toast(t('settings.pwChanged')) })
      .catch(e => settingsError(e.message)).finally(() => pok.disabled = false) }
    pr.append(newPasswordField, oldPasswordField, pok); put('account', grp(t('settings.pwGroup'), sec(pr)))
  }
  const bk = el('div', 'row')
  const bb = el('button', 'btnSecondary', t('settings.backupBtn'))
  bb.title = t('settings.backupTitle')
  bb.onclick = () => { const a = document.createElement('a'); a.href = '/api/export.zip'; a.click() }
  bk.appendChild(bb); put('storage', grp(t('settings.backup'), sec(bk)))
  const agCp = el('button', 'agentCopyBtn'); agCp.type = 'button'; agCp.append(el('span', null, t('common.copy')))
  agCp.title = t('settings.agentCopy'); agCp.setAttribute('aria-label', t('settings.agentCopy'))
  agCp.onclick = () => copyTxt(AGENT_PROMPT)
  const agRow = el('div', 'row agentRow'); agRow.append(el('span', null, t('settings.agentHint')), agCp)
  put('api', grp(t('settings.agent'), sec(agRow)))
  const keySecs = []
  const ksec = (...kids) => sec(...kids)
  const kn = keepField(el('input'), 'keyName'); kn.placeholder = t('settings.keyName'); kn.maxLength = 40; kn.setAttribute('aria-label', t('settings.keyName'))
  const roleOpts = [['editor', t('common.roleEditor')], ['reviewer', t('common.roleReviewer')]]
  const modeOpts = [['auto', t('settings.modeAuto')], ['direct', t('settings.modeDirect')], ['propose', t('settings.modePropose')]]
  const expOpts = [['', t('settings.noExpiry')], ['30', t('settings.expDays', { n: 30 })], ['90', t('settings.expDays', { n: 90 })], ['365', t('settings.expDays', { n: 365 })]]
  const keySel = (opts, val, label) => {
    const s = el('select'); s.setAttribute('aria-label', label)
    opts.forEach(([v, lab]) => { const o = el('option', null, lab); o.value = v; if (v === val) o.selected = true; s.appendChild(o) })
    return s
  }
  const rs = keepField(keySel(roleOpts, 'editor', t('common.roleAria')), 'keyRole')
  const ms = keepField(keySel(modeOpts, 'auto', t('settings.keyModeAria')), 'keyMode'); ms.title = t('settings.keyMode')
  const es = keepField(keySel(expOpts, '', t('settings.expiry')), 'keyExpiry')
  const cb = el('button', null, t('common.create')); cb.type = 'button'
  cb.onclick = e => {
    e.stopPropagation() // sync renderSettings below detaches e.target: without this the document outside-click closer hides setPop
    if (cb.disabled) return
    if (!kn.value.trim()) { settingsError(t('settings.needKeyName')); return }
    cb.disabled = true
    api('POST', '/api/keys', { name: kn.value.trim(), role: rs.value, mode: ms.value, expires_in_days: es.value ? +es.value : null })
      .then(d => { // no refetch: one POST per create, list updates locally (was POST+GET, 2 keys-bucket hits)
        lastKeySecret = d.key
        kn.value = ''; rs.value = 'editor'; ms.value = 'auto'; es.value = ''
        apiKeys = [...(apiKeys || []), { id: d.id, name: d.name, prefix: d.prefix, role: d.role, mode: d.mode, expires_at: d.expires_at || '', last_used: '', created_at: '' }]
      })
      .catch(e => settingsError(e.message)).finally(() => { renderSettings(); showKeySecret() })
  }
  kn.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); cb.click() } }
  const cr = el('div', 'keyCreateRow'); cr.append(kn, rs, ms, es, cb)
  const createSec = ksec(cr); createSec.classList.add('keyCreateSec'); keySecs.push(createSec)
  if (apiKeys === null) {
    keySecs.push(ksec(el('div', null, apiKeysLoading ? t('settings.loading') : '')))
    if (!apiKeysLoading) loadKeys()
  } else if (!apiKeys.length) keySecs.push(ksec(el('div', null, t('settings.noKeys'))))
  else {
    const rows = apiKeys.map(k => {
      const r = el('div', 'keyRow')
      const left = el('div', 'keyMain')
      const nm = el('span', 'keyName', k.name); nm.title = k.name
      const pc = keyHint(k); pc.title = k.prefix ? `tpe_${k.prefix}…` : ''
      const meta = el('span', 'val keyMeta'); meta.append(pc, el('span', null, '· ' + (k.expires_at ? t('settings.expires', { date: shortD(k.expires_at) }) : t('settings.neverExpires'))))
      left.append(nm, meta)
      const inPlace = (sel, field, msg) => { // role and mode change in place: PATCH keeps the secret alive
        sel.onchange = () => {
          const v = sel.value
          sel.disabled = true
          api('PATCH', '/api/keys/' + encodeURIComponent(k.id), { [field]: v })
            .then(d => { k[field] = d[field] || v; toast(t(msg)) })
            .catch(e => { sel.value = k[field] || (field === 'mode' ? 'auto' : 'editor'); settingsError(e.message) })
            .finally(() => { sel.disabled = false })
        }
        return sel
      }
      const rsel = inPlace(keySel(roleOpts, k.role, t('settings.roleForKey', { name: k.name })), 'role', 'settings.roleChanged')
      const msel = inPlace(keySel(modeOpts, k.mode || 'auto', t('settings.modeForKey', { name: k.name })), 'mode', 'settings.modeChanged')
      rsel.className = 'keyRoleSel'; msel.className = 'keyModeSel'; msel.title = t('settings.keyMode')
      const rb = el('button', 'btnSecondary', t('settings.revokeKey'))
      rb.onclick = () => {
        if (rb.disabled) return; rb.disabled = true
        api('DELETE', '/api/keys/' + encodeURIComponent(k.id))
          .then(() => { apiKeys = (apiKeys || []).filter(x => x.id !== k.id)
            if (lastKeySecret) lastKeySecret = '' }) // revoked secret is dead: forget it
          .catch(e => settingsError(e.message)).finally(() => renderSettings())
      }
      r.append(left, rsel, msel, rb)
      return r
    })
    keySecs.push(ksec(...rows))
  }
  const keyHelp = settingHelp('keyHelpCard', t('settings.keysAbout'), 'https://github.com/fl-grtg/typst-editor/blob/main/docs/usage/agents-and-mcp.md', t('settings.keysDocsLink'), t('settings.keysAboutText'), t('settings.keysAboutRole'), t('settings.keysAboutMode'))
  put('api', grp(t('settings.keys'), keyHelp, ...keySecs)) // keep key creation and the key list together
  const sSecs = []
  if (sessList === null) {
    sSecs.push(sec(el('div', null, sessLoading ? t('settings.loading') : '')))
    if (!sessLoading) loadSess()
  } else if (!sessList.length) sSecs.push(sec(el('div', null, t('settings.noSessions'))))
  else {
    const srows = sessList.map(s => {
      const r = el('div', 'row wrap sessRow')
      const left = el('div', 'sessLeft')
      const nm = el('span', 'sessName', s.current ? t('settings.thisDevice') : String(s.id || '').slice(0, 8))
      if (!s.current) nm.title = s.id
      const os = s.os || t('settings.osUnknown')
      const ex = el('span', 'val', `${os} · ${t('settings.expires', { date: shortD(s.expires) })}`)
      ex.title = s.expires || t('settings.never')
      left.append(nm, ex)
      const rb = el('button', 'btnSecondary', t('settings.endSession'))
      rb.setAttribute('aria-label', t('settings.endSession') + ': ' + (s.current ? t('settings.thisDevice') : String(s.id || '').slice(0, 8)))
      rb.onclick = () => {
        if (rb.disabled) return; rb.disabled = true
        api('DELETE', '/api/sessions/' + encodeURIComponent(s.id))
          .then(() => { if (s.current) location.reload(); sessList = (sessList || []).filter(x => x.id !== s.id) })
          .catch(e => settingsError(e.message)).finally(() => renderSettings())
      }
      r.append(left, rb)
      return r
    })
    sSecs.push(sec(...srows))
  }
  put('sessions', grp(t('settings.sessions'), ...sSecs))
  const dr = el('div', 'accountForm accountDeleteForm')
  const dpw = keepField(el('input'), 'deleteCurrentPassword'); dpw.type = 'password'; dpw.name = 'current-password-delete-account'; dpw.autocomplete = 'current-password'; dpw.placeholder = t('settings.currentPasswordPlaceholder'); dpw.setAttribute('aria-label', t('settings.confirmWithPassword'))
  const deletePasswordField = el('label', 'accountField'); deletePasswordField.append(el('span', null, t('settings.confirmWithPassword')), dpw)
  const db = el('button', 'btnDanger', t('settings.deleteAccount'))
  db.onclick = async () => {
    if (db.disabled) return
    if (hasPassword && !dpw.value) { settingsError(t('settings.needPwDel')); return }
    if (!await ask(t('settings.delAccount'), { noInput: true, ok: t('common.delete'), danger: true })) return
    if (!await ask(t('settings.delSure'), { ph: 'DELETE' }).then(v => v === 'DELETE')) return
    db.disabled = true
    api('POST', '/api/me/delete', { password: hasPassword ? dpw.value : '', confirm: 'DELETE' })
      .then(() => { location.reload() })
      .catch(e => settingsError(e.message)).finally(() => db.disabled = false)
  }
  if (hasPassword) dr.append(deletePasswordField, db); else dr.append(db)
  put('account', grp(t('settings.deleteAccount'), sec(dr)))
  content.scrollTop = keepScroll
}
window.openSettingsCategory = id => {
  if (!SETTINGS_CATS.some(([cat]) => cat === id)) return
  settingsCategory = id
  // Deferred: the opening click may still bubble to the outside-click closer, which would hide the fresh popover.
  setTimeout(() => {
    if ($('setPop').style.display === 'none') showPop('setPop')
    renderSettings()
    try { $('setPop').querySelector('.setNavItem.active')?.focus() } catch (e) {}
  }, 0)
}
new MutationObserver(() => {
  const open = $('setPop').style.display !== 'none'
  document.body.classList.toggle('settings-open', open)
  if (!open) {
    window.closeMenu?.(false)
    try { scResetRecordingState() } catch (e) {}
    try { scQuery = ''; scQueryIsCombo = false } catch (e) {} // next open starts with the full shortcut list
    $('setPop').querySelectorAll('input[type="password"], [data-setting-field="gitToken"], [data-setting-field="zoteroApiKey"]').forEach(input => { input.value = '' })
    gitTokenForget = false
  }
}).observe($('setPop'), { attributes: true, attributeFilter: ['style'] })
$('avPick').onclick = e => e.stopPropagation()
$('avPick').onchange = () => { // square, AV_SIZE, center
  const f = $('avPick').files[0]; $('avPick').value = ''
  if (!f) return
  const im = new Image()
  im.onload = () => {
    const c = document.createElement('canvas'); c.width = c.height = AV_SIZE
    const s = Math.min(im.width, im.height)
    c.getContext('2d').drawImage(im, (im.width - s) / 2, (im.height - s) / 2, s, s, 0, 0, AV_SIZE, AV_SIZE)
    api('POST', '/api/me/avatar', { img: c.toDataURL('image/png') })
      .then(() => { avatarV++; paintMe(); renderPeers(); renderSettings() })
      .catch(e => settingsError(e.message))
    URL.revokeObjectURL(im.src)
  }
  im.onerror = () => URL.revokeObjectURL(im.src)
  im.src = URL.createObjectURL(f)
}
// drag pane border (browser remembers pos)
function updSplitAria() { try { $('split').setAttribute('aria-valuenow', Math.round(parseFloat($('leftCol').style.width) || 50)) } catch (e) {} }
function updSideAria() { try { $('sideSplit').setAttribute('aria-valuenow', Math.round(sideEl.getBoundingClientRect().width)) } catch (e) {} }
function updVsplitAria() { try { $('vsplit').setAttribute('aria-valuenow', Math.round($('leftCol').getBoundingClientRect().height)) } catch (e) {} }
try { const w = +localStorage.getItem('typst_split'); if (w >= SPLIT_MIN && w <= SPLIT_MAX) $('leftCol').style.width = clampSplit(w) + '%' } catch (e) {}
$('split').addEventListener('mousedown', e => {
  e.preventDefault()
  const r0 = $('mid').getBoundingClientRect(), x0 = e.clientX, w0 = $('leftCol').getBoundingClientRect().width
  $('split').classList.add('drag')
  const mv = ev => {
    $('leftCol').style.width = clampSplit((w0 + ev.clientX - x0) / r0.width * 100) + '%'
    updSplitAria()
  }
  const up = () => {
    removeEventListener('mousemove', mv); removeEventListener('mouseup', up)
    $('split').classList.remove('drag')
    lsSet('typst_split', parseFloat($('leftCol').style.width))
  }
  addEventListener('mousemove', mv); addEventListener('mouseup', up)
})
$('split').addEventListener('pointerdown', e => {
  if (e.pointerType === 'mouse') return
  $('split').dispatchEvent(new MouseEvent('mousedown', { clientX: e.clientX }))
})
$('navToggle').onclick = () => {
  document.body.classList.toggle('noside'); updScrim()
  const open = !document.body.classList.contains('noside')
  $('navToggle').setAttribute('aria-pressed', String(open)) // pressed = sidebar open, not hidden
  $('navToggle').setAttribute('aria-expanded', String(open)) // disclose pattern for SR
  if (open && matchMedia('(max-width:720px)').matches) { // drawer opened: focus first control
    const f = $('side').querySelector('input,button')
    if (f) setTimeout(() => { try { f.focus() } catch (e) {} }, 60)
  }
}
function updScrim() {
  const mob = matchMedia('(max-width:720px)').matches
  $('scrim').style.display = mob && !document.body.classList.contains('noside') ? '' : 'none'
}
$('scrim').onclick = () => { document.body.classList.add('noside'); updScrim(); $('navToggle').setAttribute('aria-pressed', 'false'); $('navToggle').setAttribute('aria-expanded', 'false'); $('navToggle').focus() } // drawer closed: focus back to toggle
function autoCloseDrawer() { if (matchMedia('(max-width:720px)').matches) { document.body.classList.add('noside'); updScrim() } }
const sideEl = $('side') // drag sidebar width, 150-420px
try { const sw = +localStorage.getItem('typst_side'); if (sw >= SIDE_MIN && sw <= SIDE_MAX) sideEl.style.width = sw + 'px' } catch (e) {}
$('sideSplit').addEventListener('mousedown', e => {
  e.preventDefault()
  document.body.classList.add('sideDrag')
  $('sideSplit').classList.add('drag')
  const x0 = e.clientX, w0 = sideEl.getBoundingClientRect().width
  const mv = ev => { sideEl.style.width = Math.max(SIDE_MIN, Math.min(SIDE_MAX, w0 + ev.clientX - x0)) + 'px'; updSideAria() }
  const up = () => {
    removeEventListener('mousemove', mv); removeEventListener('mouseup', up)
    $('sideSplit').classList.remove('drag')
    document.body.classList.remove('sideDrag')
    lsSet('typst_side', parseFloat(sideEl.style.width))
  }
  addEventListener('mousemove', mv); addEventListener('mouseup', up)
})
function vStart(y0) { // mobile: drag editor height (mouse + touch)
  const r = $('mid').getBoundingClientRect(), h0 = $('leftCol').getBoundingClientRect().height
  const set = dy => {
    $('leftCol').style.flex = 'none'
    $('leftCol').style.height = Math.max(120, Math.min(r.height - 120, h0 + dy)) + 'px'
    updVsplitAria()
  }
  const mm = e => set(e.clientY - y0), tm = e => set(e.touches[0].clientY - y0)
  const up = () => {
    removeEventListener('mousemove', mm); removeEventListener('mouseup', up)
    removeEventListener('touchmove', tm); removeEventListener('touchend', up)
  }
  addEventListener('mousemove', mm); addEventListener('mouseup', up)
  addEventListener('touchmove', tm, { passive: true }); addEventListener('touchend', up)
}
$('vsplit').addEventListener('mousedown', e => { e.preventDefault(); vStart(e.clientY) })
$('vsplit').addEventListener('touchstart', e => vStart(e.touches[0].clientY), { passive: true })
kb($('sideSplit'), () => { document.body.classList.toggle('noside'); updScrim() }) // keyboard: like menu
$('sideSplit').addEventListener('keydown', e => { // arrows: resize sidebar width
  const cur = Math.round(sideEl.getBoundingClientRect().width)
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    e.preventDefault()
    sideEl.style.width = Math.max(SIDE_MIN, Math.min(SIDE_MAX, cur + (e.key === 'ArrowRight' ? 10 : -10))) + 'px'
    updSideAria()
    lsSet('typst_side', parseFloat(sideEl.style.width))
  }
})
kb($('split'), () => { $('leftCol').style.width = '50%'; updSplitAria(); lsSet('typst_split', 50) }) // keyboard: reset width
$('split').addEventListener('keydown', e => {
  const cur = parseFloat($('leftCol').style.width) || 50
  if (e.key === 'ArrowLeft') { $('leftCol').style.width = clampSplit(cur - 2) + '%'; updSplitAria(); lsSet('typst_split', parseFloat($('leftCol').style.width)); e.preventDefault() }
  if (e.key === 'ArrowRight') { $('leftCol').style.width = clampSplit(cur + 2) + '%'; updSplitAria(); lsSet('typst_split', parseFloat($('leftCol').style.width)); e.preventDefault() }
})
kb($('vsplit'), () => { $('leftCol').style.height = ''; $('leftCol').style.flex = ''; updVsplitAria() }) // keyboard: reset height
$('vsplit').addEventListener('keydown', e => { // arrows: resize editor height
  if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
  e.preventDefault()
  const r = $('mid').getBoundingClientRect(), h = $('leftCol').getBoundingClientRect().height
  $('leftCol').style.flex = 'none'
  $('leftCol').style.height = Math.max(120, Math.min(r.height - 120, h + (e.key === 'ArrowDown' ? 20 : -20))) + 'px'
  updVsplitAria()
})
matchMedia('(max-width:720px)').addEventListener('change', m => { // back on desktop: clear fixed height
  if (!m.matches) { $('leftCol').style.height = ''; $('leftCol').style.flex = ''; document.body.classList.remove('noside') }
  else document.body.classList.add('noside')
  updScrim()
})
function setView(m) { // 3-way segment: editor | split | read (not 1 read-mode button)
  document.body.classList.toggle('read', m === 'read')
  document.body.classList.toggle('editonly', m === 'editor')
  for (const [id, on] of [['vEdit', m === 'editor'], ['vSplit', m === 'split'], ['vRead', m === 'read']]) {
    $(id).classList.toggle('on', on)
    $(id).setAttribute('aria-pressed', on)
  }
  $('leftCol').style.height = ''; $('leftCol').style.flex = '' // mobile drag height must not survive view switch
  updVsplitAria()
  if (m !== 'editor') scrollApplyPreview() // preview was hidden on open: apply the saved spot now
  if (m !== 'read') scrollApplyEditor() // editor was hidden on open: same for its saved line
  if (popAnchor != null) movePop()
}
$('vEdit').onclick = () => setView('editor')
$('vSplit').onclick = () => setView('split')
$('vRead').onclick = () => setView('read')
// editor font + preview zoom (edSize/pvZoom declared above)
function setEd(v) { edSize = Math.max(ED_MIN, Math.min(ED_MAX, Math.round(v))); applyEd(); saveSet() }
window.editorFont = { min: ED_MIN, max: ED_MAX, step: ED_STEP, get: () => edSize, set: setEd } // the slider rows mirror the Settings value
function setPv(v) { // explicit % leaves fit modes, slots follow at once (not via the zoomV observer only)
  if (pvZoomMode !== 'pct') pvModeSet('pct')
  pvZoom = Math.max(PV_MIN, Math.min(PV_MAX, Math.round(v)))
  applyPv(); saveSet(); pvRelayout()
}
function stepPv(d) { setPv(pvZoom + d) }
window.previewZoom = { min: PV_MIN, max: PV_MAX, step: PV_SLIDER_STEP, get: () => pvZoom, set: setPv } // View > Preview options slider mirrors the Settings row
function applyEd() {
  const lh = Math.round(edSize * 1.5)
  $('cmWrap').style.setProperty('--ed', edSize + 'px')
  $('cmWrap').style.setProperty('--lh', lh + 'px')
  $('editWrap').style.setProperty('--lh', lh + 'px')
  paintSteps()
  if (popAnchor != null) movePop()
}
function applyPv() {
  const z = $('zoomV'); if (z) z.textContent = pvZoom + '%'
  document.querySelectorAll('#preview canvas').forEach(sizeCanvas)
  paintSteps()
}
function paintSteps() { // dead clicks give no feedback: disable the zoom buttons at the bounds (font slider shows its value)
  try {
    const zM = $('zMinus'), zP = $('zPlus')
    if (zM) zM.disabled = pvZoom <= PV_MIN
    if (zP) zP.disabled = pvZoom >= PV_MAX
  } catch (e) {}
}
let syncOn = true, syncT = 0, syncMiss = false, syncView = -1 // click sync preview->editor, scroll-follow pos (-1: use cursor)
let syncEdOff = 0 // preview click point relative to the viewport center: scroll-follow starts where the reader clicked
let syncEdX = -1 // clicked column as a share of the page width: two-column previews follow that column, not the gutter
let syncEdMiss = false // follow hit a page whose text index was still being built: retry once it is done
let followAll = true // true: cursor/scroll/jumps move the preview; false: only a click syncs
try { const s = localStorage.getItem('typst_sync'); if (s === '0' || s === '1') syncOn = s === '1' } catch (e) {} // F25: follow persisted (string compare: +null === 0 would flip the default)
followAll = syncOn // before the split one flag switched both: a sync-off user stays off
try { const s = localStorage.getItem('typst_follow_all'); if (s === '0' || s === '1') followAll = s === '1' } catch (e) {}
function applySyncBtn() { const b = $('syncBtn'); if (!b) return; b.classList.toggle('on', syncOn); b.setAttribute('aria-pressed', syncOn) } // F25: button mirrors persisted state
function applyFollowBtn() { const b = $('followBtn'); if (!b) return; b.classList.toggle('on', followAll); b.setAttribute('aria-pressed', followAll) }
let syncSkip = false // our own jump selects a line: that selection is not a cursor move
let cmSelT = 0 // last cursor move: an editor scroll right after it is cursor-follow, not a reader scroll
let syncEdge = 0 // reader scrolled the editor to its very top (-1) or bottom (1): the preview goes to its own end too
const SYNC_EDGE_PX = 2 // scroll distance to an end that still counts as that end
function scrollEdge(el) { return el.scrollHeight - el.clientHeight <= 2 * SYNC_EDGE_PX ? 0 : el.scrollTop <= SYNC_EDGE_PX ? -1 : el.scrollTop + el.clientHeight >= el.scrollHeight - SYNC_EDGE_PX ? 1 : 0 }
function queueSyncPv(at, edge) { // throttle: continuous cursor/scroll movement still updates the preview (no wait-for-idle)
  if (syncSkip) return
  if (!followAll) return
  syncView = Number.isFinite(at) ? at : -1
  syncEdge = edge || 0
  if (syncT) return // a run is already scheduled and reads the latest position
  syncT = setTimeout(() => { syncT = 0; syncToPv() }, SYNC_MS)
}
const SCROLL_LEAD_MS = 400 // the pane the reader touched last leads; the other one only follows it
let scrollLead = '', scrollLeadT = 0, linkPvRaf = 0, linkEdRaf = 0
function leadBy(pane) { scrollLead = pane; scrollLeadT = Date.now() }
function leads(pane) { return scrollLead === pane && Date.now() - scrollLeadT < SCROLL_LEAD_MS }
function queueLinkPv() { if (!linkPvRaf) linkPvRaf = requestAnimationFrame(() => { linkPvRaf = 0; linkPv() }) } // one step per frame: the preview moves with the editor, not after it
function linkPv() { // reader scroll in the editor: the preview stands on the same spot, between the anchored lines around the middle
  const fileTab = syncEdTab(), sc = cm.scrollDOM, pv = $('preview')
  if (!followAll || !docId || tplName || (activeFile && !fileTab) || (scrollRestore && !scrollRestore.pv)) return
  if (!pv.scrollHeight || document.body.classList.contains('editonly')) return
  const edge = scrollEdge(sc)
  let y = null
  if (edge && !fileTab) y = edge < 0 ? 0 : pv.scrollHeight - pv.clientHeight // the first or last line on screen: so is the first or last page
  else try { y = smScrollPv() } catch (e) { y = null }
  if (y == null) { try { queueSyncPv(cm.elementAtHeight(sc.scrollTop + sc.clientHeight / 2).from, edge) } catch (e) {} return } // no word on paper nearby: the line follow
  smoothStop(pv)
  syncMiss = false
  syncEdOff = 0
  pv.scrollTop = Math.max(0, Math.min(pv.scrollHeight - pv.clientHeight, y))
  pvSelfWrite(pv)
}
function queueLinkEd() { if (!linkEdRaf) linkEdRaf = requestAnimationFrame(() => { linkEdRaf = 0; linkEd() }) }
function linkEd() { // reader scroll in the preview: the editor stands on the same spot, between the anchored words around the reading point
  const fileTab = syncEdTab(), pv = $('preview'), sc = cm.scrollDOM
  if (!followAll || !docId || tplName || (activeFile && !fileTab)) return
  if (!pv.clientHeight || document.body.classList.contains('editonly')) return
  if (!fileTab && scrollEdge(pv)) { syncToEd(); return } // the first or last page: the first or last line
  let y = null
  try { y = smScrollEd(syncEdOff, syncEdX >= 0 ? syncEdX : null) } catch (e) { y = null }
  if (y == null) { queueSyncEd(); return } // no word of this file near the reading point: the page follow
  smoothStop(sc)
  syncEdMiss = false
  sc.scrollTop = Math.max(0, Math.min(sc.scrollHeight - sc.clientHeight, y))
  pvSelfWrite(sc)
}
try { // the editor view: a reader scroll moves the preview in step, not only the cursor
  const sc = cm.scrollDOM
  sc.addEventListener('wheel', () => { smoothStop(sc); leadBy('ed') }, { passive: true })
  for (const ev of ['pointerdown', 'touchstart', 'keydown']) sc.addEventListener(ev, () => leadBy('ed'), { passive: true })
  sc.addEventListener('scroll', () => {
    if (!followAll || syncSkip) return
    if (smoothWrote(sc)) return // our own glide/follow wrote it
    if (Date.now() - cmSelT < 150) return // a cursor move already synced the cursor
    if (leads('pv')) return // the preview leads: CodeMirror settling under our follow is no reader scroll
    smoothStop(sc) // scrollbar drag/touch/page key: the reader owns the editor view
    syncEdMiss = false // a pending follow from the preview must not pull the editor back
    leadBy('ed')
    queueLinkPv()
  }, { passive: true })
} catch (e) {}
let syncEdT = 0
function syncEdTab() { return !!activeFile && !window.changeSession && /.typ$/i.test(activeFile) } // an included chapter is on the page too: its own text can follow the reading point
function queueSyncEd() { // preview scroll -> editor view: throttled, never moves the cursor
  if (!followAll || !docId || tplName || (activeFile && !syncEdTab())) return
  if (syncEdT) return
  syncEdT = setTimeout(() => { syncEdT = 0; syncToEd() }, SYNC_MS)
}
function syncToEd() {
  const fileTab = syncEdTab()
  if (!followAll || !docId || tplName || (activeFile && !fileTab)) return
  const pv = $('preview')
  if (!pv.clientHeight || document.body.classList.contains('editonly')) return
  const edge = !fileTab && scrollEdge(pv)
  if (edge) { // the first or last page is on screen: so is the first or last line
    syncEdMiss = false
    if (edge < 0) smoothFollow(cm.scrollDOM, 0)
    else { // CodeMirror measures lazily rendered lines on the way down: let it bring the end in, then sit flush on it
      cm.dispatch({ effects: EditorView.scrollIntoView(cm.state.doc.length, { y: 'end' }) })
      requestAnimationFrame(() => { const sc = cm.scrollDOM; sc.scrollTop = sc.scrollHeight; pvSelfWrite(sc) })
    }
    return
  }
  const pi = pvViewPage(pv, syncEdOff), slot = pi >= 0 ? pv.querySelectorAll('.pvPage')[pi] : null
  if (!slot) return
  const pr = pv.getBoundingClientRect(), sr = slot.getBoundingClientRect()
  const frac = Math.max(0, Math.min(1, (pr.top + pv.clientHeight / 2 + syncEdOff - sr.top) / (sr.height || 1)))
  const items = pvTexts[pi] || []
  if (!items.length) { // page without text (full-page image, scan) or index still building: section + page ratio still points at a line
    syncEdMiss = !pvTextDone[pi]
    if (fileTab) return // a file tab has no page ratio of its own
    const vh = (pvPageSize && pvPageSize.height) || 1
    const line = pvPageHint(pi, cm.state.doc.lines || 1, pvTexts.length, pvSecAtY(pi, frac * vh), frac)
    smoothFollow(cm.scrollDOM, cmTop(posOfLine(getT(), line)))
    return
  }
  syncEdMiss = false
  const vh = items[0].vh || 1, vw = items[0].vw || 1
  const at = pvSecAtY(pi, frac * vh), line = pvPageHint(pi, cm.state.doc.lines || 1, pvTexts.length, at, frac)
  const rx = (syncEdX >= 0 ? syncEdX : 0.5) * vw, ry = frac * vh
  const row = it => Math.round(Math.max(0, Math.abs(it.y - ry) - (it.h || 10) / 2) / 4) // the line at the reading point first: a short left-aligned line must not lose to the line above that spans the middle
  const near = items.filter(it => /\p{L}/u.test(it.s || '')).map(it => ({ it, d: pvItemDist(it, rx, ry, 1, 1) })).sort((a, b) => row(a.it) - row(b.it) || a.d - b.d) // no running header/footer, no needle-less lone letters
    .filter(({ it }) => it.y >= vh * 0.05 && it.y <= vh * 0.95
      && (syncText(it.s || '').length >= 4 || pvBlockLines(items, it).length > 1)).slice(0, 3)
  const M = smMap()
  for (const { it } of near) { // real text under the reading point: exact, even inside large figures
    const tk = smTokenAt(M, pi, items.indexOf(it), 0), res = tk && M.own[tk.ti] ? smWordAt(M, tk.ti, 0) : null // reading follow: owned words only, generated text has no line of its own
    if (!res || res.key !== (activeFile || '')) continue
    const pos = res.at, ln = cm.state.doc.lineAt(Math.min(pos, cm.state.doc.length)).number, sec = pvSecAtLine(ln)
    if (!sec ? (fileTab || pi === 0 || !pvSections().length) : sec.page <= pi && pi <= sec.endPage) { smoothFollow(cm.scrollDOM, cmTop(pos)); return } // no heading with a page at all: any page's text may name its line // another page's text (header, repeated title): not this spot
  }
  if (fileTab && !at.sec) return // main-document text at the reading point: the chapter tab stays where it is
  smoothFollow(cm.scrollDOM, cmTop(posOfLine(getT(), line)))
}
try { for (const ev of ['pointerdown', 'touchstart', 'keydown']) $('preview').addEventListener(ev, () => leadBy('pv'), { passive: true }) } catch (e) {}
try { $('preview').addEventListener('wheel', () => { // a reader wheel wins over a pending sync retry
  leadBy('pv')
  if (syncT) { clearTimeout(syncT); syncT = 0 } // no pending cursor sync may yank the preview back
  syncMiss = false // nor the retry from a render that started before the reader scrolled
  syncEdge = 0
}, { passive: true }) } catch (e) {}
try { $('preview').addEventListener('scroll', () => { // reader scroll: the editor view moves along
  const pv = $('preview')
  if (Math.abs(pv.scrollTop - pvSelfTop) < 2) return // this app wrote it: follow or a jump, not the reader
  if (leads('ed')) return // the editor leads: a page settling under our follow is no reader scroll
  smoothStop(pv) // scrollbar drag/touch/keyboard: the reader wins over a running animation
  if (syncT) { clearTimeout(syncT); syncT = 0 } // the reader took over: no pending cursor sync may yank the preview back
  syncMiss = false // nor the retry from a render that started before the reader scrolled
  syncEdge = 0
  leadBy('pv')
  queueLinkEd()
}, { passive: true }) } catch (e) {}
$('preview').addEventListener('click', async e => { // preview -> editor: the word, formula or picture under the click, free space takes the nearest line
  if (e.target.closest && e.target.closest('.pvLinks a')) return // PDF link: native open or internal jump, never source sync
  if (window.Present?.isOn()) return // slides: a preview click must not move the hidden editor
  if (!syncOn || !docId || tplName) return
  const pv = $('preview')
  smoothStop(pv) // an explicit click wins over a jump or follow still in flight
  const cv = e.target.closest ? e.target.closest('canvas') : null
  const pi = cv && pvTexts.length ? pvCanvasList().indexOf(cv) : -1 // canvas only, ignore .empty divs
  if (pi < 0) return
  const items = pvTexts[pi] || []
  if (!items.length && !pvTextDone[pi]) return // render between reset and swap: the old canvas has no anchors yet
  const r = cv.getBoundingClientRect()
  const x = e.clientX - r.left, y = e.clientY - r.top
  const vw = (items[0] && items[0].vw) || cv.width || 1
  const vh = (items[0] && items[0].vh) || cv.height || 1
  syncEdOff = Math.max(1 - pv.clientHeight / 2, Math.min(pv.clientHeight / 2 - 1, e.clientY - (pv.getBoundingClientRect().top + pv.clientHeight / 2)))
  syncEdX = x / (r.width || 1) // the clicked column keeps owning follow on two-column pages
  if (await spClick(pi, x, y, r.width, r.height)) return // exact: the compiler knows which letter it put there
  if (await smClick(pi, items, x, y, r.width / vw, r.height / vh, r.width, r.height, cv) || activeFile) return
  const at = pvSecAtY(pi, y / (r.height || 1) * vh) // a page without text (pagebreaks, a full-page drawing): the section it belongs to
  if (at && at.sec) jumpPos(posOfLine(getT(), at.sec.line))
})
$('syncBtn').onclick = () => { syncOn = !syncOn; lsSet('typst_follow_all', followAll ? 1 : 0); lsSet('typst_sync', syncOn ? 1 : 0); applySyncBtn(); try { updPos() } catch (e) {} } // eye first: a dropped second write must not re-arm the legacy fallback
$('followBtn').onclick = () => { followAll = !followAll; lsSet('typst_follow_all', followAll ? 1 : 0); applyFollowBtn() }
applySyncBtn() // F25: persisted follow state on boot
applyFollowBtn()
try { updPos() } catch (e) {} // F24: status filled before first keystroke
function fitPv() { // fit paper exactly to preview width, centered via margin
  const c = document.querySelector('#preview canvas')
  const avail = $('preview').clientWidth - 32
  if (c && avail > 0) {
    pvZoom = Math.max(PV_MIN, Math.min(PV_MAX, Math.round(avail / (c.width / 2) * 100)))
    applyPv(); saveSet()
  }
}
function sizeCanvas(c) { // CSS width from zoom only, never touch backing (canvas.width)
  if (c.closest('.pvPage')) { if (c.closest('.pvPage').dataset.done) pvFitCanvas(c); return }
  c.style.width = (c.width / (+c.dataset.s || 2) * pvZoom / 100) + 'px'
  c.style.maxWidth = document.body.classList.contains('read') ? (8.2 * pvZoom) + 'px' : 'none' // none: zoom may exceed container, preview scrolls
  c.style.height = 'auto'
}
$('zMinus').onclick = () => stepPv(-PV_STEP)
$('zPlus').onclick = () => stepPv(PV_STEP)
$('fitBtn').onclick = fitPv
applyEd() // apply saved font at once
applyPv()
updExports()
closeView() // boot with no doc: onboarding card, no blobs, no comment button, read-only
try { if (matchMedia('(max-width:720px)').matches) document.body.classList.add('noside') } catch (e) {} // mobile: sidebar closed
updScrim()
