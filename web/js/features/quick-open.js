// Ctrl+P quick open: fuzzy file names, the current project first, then every other project.
function quickScore(q, name, path) { // subsequence match: earlier, tighter and name-only hits rank higher (-1 = no match)
  if (!q) return 0
  const hay = path.toLowerCase(), base = name.toLowerCase()
  if (base.startsWith(q)) return 1000 - base.length
  const inName = base.indexOf(q)
  if (inName >= 0) return 800 - inName
  const inPath = hay.indexOf(q)
  if (inPath >= 0) return 600 - inPath
  let at = 0, gaps = 0
  for (const ch of q) {
    const i = hay.indexOf(ch, at)
    if (i < 0) return -1
    gaps += i - at; at = i + 1
  }
  return 300 - gaps
}
function quickItems(q) {
  const cur = navPid(), out = []
  for (const p of navProjectsByRecent()) {
    for (const e of navEntries(p)) {
      const name = navBase(e.path), score = quickScore(q, name, e.path)
      if (score < 0) continue
      out.push({ p, e, name, score: score + (p.id === cur ? 2000 : 0) + (e.path === navActivePath() && p.id === cur ? -50 : 0) })
    }
  }
  if (!q) return out.filter(x => x.p.id === cur).sort((a, b) => navCmp(a.e.path, b.e.path)).slice(0, 60)
  return out.sort((a, b) => b.score - a.score || navCmp(a.e.path, b.e.path)).slice(0, 60)
}
function closeQuickOpen(refocus = true) {
  const box = document.getElementById('quickOpen')
  if (!box) return
  const back = box.backTo
  box.remove()
  if (refocus && back && back.isConnected) try { back.focus() } catch (e) {}
}
function openQuickOpen() {
  if (document.getElementById('quickOpen')) { document.querySelector('#quickOpen input')?.select(); return }
  if (window.closeMenu) window.closeMenu(false)
  const wrap = el('div'); wrap.id = 'quickOpen'; wrap.backTo = document.activeElement
  const card = el('div', 'qoCard'); card.setAttribute('role', 'dialog'); card.setAttribute('aria-modal', 'true'); card.setAttribute('aria-label', t('nav.qoLabel'))
  const inp = el('input'); inp.placeholder = t('nav.qoPh'); inp.setAttribute('aria-label', t('nav.qoPh')); inp.autocomplete = 'off'; inp.spellcheck = false
  inp.setAttribute('role', 'combobox'); inp.setAttribute('aria-controls', 'qoList'); inp.setAttribute('aria-expanded', 'true')
  const list = el('div', 'qoList'); list.id = 'qoList'; list.setAttribute('role', 'listbox')
  card.append(inp, list); wrap.append(card)
  let pick = 0, shown = []
  const paint = () => {
    const q = inp.value.trim().toLowerCase()
    shown = quickItems(q)
    pick = Math.max(0, Math.min(pick, shown.length - 1))
    list.replaceChildren()
    shown.forEach((it, i) => {
      const row = el('div', 'qoRow' + (i === pick ? ' on' : ''))
      row.id = 'qoOpt' + i; row.setAttribute('role', 'option'); row.setAttribute('aria-selected', String(i === pick))
      const ico = el('span', 'ti ti-' + treeKind(it.e.path)); ico.innerHTML = treeIcon(treeKind(it.e.path))
      const name = el('span', 'qoName'); name.append(treeMark(it.name, q))
      const where = [it.p.id === navPid() ? '' : it.p.title, navDir(it.e.path)].filter(Boolean).join(' / ')
      row.append(ico, name, el('span', 'qoPath', where))
      row.onmousemove = () => { if (pick !== i) { pick = i; mark() } }
      row.onclick = () => choose(i)
      list.append(row)
    })
    if (!shown.length) list.append(el('div', 'qoEmpty', t('nav.qoNone')))
    mark()
  }
  const mark = () => {
    list.querySelectorAll('.qoRow').forEach((r, i) => { r.classList.toggle('on', i === pick); r.setAttribute('aria-selected', String(i === pick)) })
    inp.setAttribute('aria-activedescendant', shown.length ? 'qoOpt' + pick : '')
    list.querySelector('.qoRow.on')?.scrollIntoView({ block: 'nearest' })
  }
  const choose = i => {
    const it = shown[i]
    if (!it) return
    closeQuickOpen(false)
    openEntry(it.p, it.e).then(() => cm.focus()).catch(e => toast(e.message))
  }
  inp.oninput = () => { pick = 0; paint() }
  inp.onkeydown = e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); pick = Math.min(shown.length - 1, pick + 1); mark() }
    else if (e.key === 'ArrowUp') { e.preventDefault(); pick = Math.max(0, pick - 1); mark() }
    else if (e.key === 'Enter') { e.preventDefault(); choose(pick) }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeQuickOpen() }
    else if (e.key === 'Tab') e.preventDefault()
  }
  wrap.onpointerdown = e => { if (e.target === wrap) closeQuickOpen() }
  document.body.append(wrap)
  paint()
  inp.focus()
  refreshProject().then(() => { if (wrap.isConnected) paint() }) // files added elsewhere since the last list
}
