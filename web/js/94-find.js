// --- Find + replace: bottom bar (Ctrl+F), hits as marks, Enter = next ---
let findOpen = false, findHits = [], findI = 0, findCase = false, findRe = false // F10: regex toggle; hits are {a,b} (literal: b = a + q.length)
let findWithTimer = 0, findWithN = 0
function openFind() {
  if (!$('app').classList.contains('on')) return
  findOpen = true; $('find').style.display = ''
  const m = cm.state.selection.main
  if (!m.empty) $('fQ').value = getT().slice(m.from, m.to).split('\n')[0].slice(0, 80) // selection becomes search
  markFind(); $('fQ').focus(); $('fQ').select()
}
function findWith(q) { // sidebar content hit: wait for the freshly opened text, then find the term in it
  const n = ++findWithN
  clearTimeout(findWithTimer)
  if (!q) return
  let left = 60 // up to ~6s: the Yjs sync can trail the open by a few frames
  const run = () => {
    if (n !== findWithN) return
    if (!getT() && left-- > 0) { findWithTimer = setTimeout(run, 100); return }
    if (!$('app').classList.contains('on')) return
    scrollRestore = null // a content hit wins over the saved reading spot
    // the sidebar counts plain case-insensitive text: a leftover regex/case toggle would find something else (or "bad regex")
    findCase = false; findRe = false
    for (const [id, on] of [['fCase', findCase], ['fRe', findRe]]) { $(id).classList.toggle('on', on); $(id).setAttribute('aria-pressed', String(on)) }
    openFind()
    $('fQ').value = q
    markFind(true)
    $('fQ').focus(); $('fQ').select()
  }
  run()
}
function closeFind() {
  findOpen = false; $('find').style.display = 'none'
  cm.dispatch({ effects: setFind.of(RangeSet.of([])) }); cm.focus()
}
function paintFind(sel) { // hits blue, current orange; sel = also jump
  cm.dispatch({ effects: setFind.of(RangeSet.of(findHits.map((h, i) =>
    Decoration.mark({ class: i === findI ? 'cm-find-cur' : 'cm-find' }).range(h.a, h.b)), true)) })
  if (sel && findHits.length) {
    const h = findHits[findI]
    cm.dispatch({ selection: { anchor: h.a, head: h.b } })
    cmGlide(h.a)
  }
  const q = $('fQ').value
  $('fN').textContent = findHits.length ? (findI >= 0 ? (findI + 1) + '/' + findHits.length : '' + findHits.length) : (q ? '0' : '')
}
const FIND_PAINT_CAP = 500
function findScan(q, cap) { // [{a,b}], null for a bad regex. Literal search also runs as a regex over the original text, so offsets stay exact
  let re
  try { re = new RegExp(findRe ? q : q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), findCase ? 'g' : 'gi') } catch (e) { return null }
  const hits = []
  try {
    for (const m of getT().matchAll(re)) {
      if (hits.length >= cap) break
      if (m[0].length) hits.push({ a: m.index, b: m.index + m[0].length })
    } // zero-length matches skipped (matchAll steps on by itself, no hang)
  } catch (e) { return null }
  return hits
}
function markFind(sel = true) { // sel=false: recount only, never steal selection/scroll (typing beside an open find)
  findHits = []; findI = -1
  const q = $('fQ').value
  if (!q) { paintFind(false); return }
  const hits = findScan(q, FIND_PAINT_CAP)
  if (!hits) { cm.dispatch({ effects: setFind.of(RangeSet.of([])) }); $('fN').textContent = t('find.badRegex'); return }
  findHits = hits
  if (!findHits.length) { paintFind(false); return }
  if (!sel) { paintFind(false); return } // all blue, none current: cursor stays where the user works
  findI = findHits.findIndex(h => h.a >= cm.state.selection.main.head)
  if (findI < 0) findI = 0
  paintFind(true)
}
function stepFind(d) {
  if (!findHits.length) return
  if (findI < 0 || findI >= findHits.length) findI = d > 0 ? -1 : 0 // resume from the ends when nothing is current
  findI = (findI + d + findHits.length) % findHits.length
  paintFind(true)
}
function doRep(all) {
  if (!cm.state.facet(EditorView.editable)) return
  const q = $('fQ').value, r = $('fR').value
  if (!q || !findHits.length) return
  if (findI < 0 || findI >= findHits.length) { const hd = cm.state.selection.main.head; findI = findHits.findIndex(h => hd >= h.a && hd <= h.b); if (findI < 0) findI = findHits.findIndex(h => h.a >= hd); if (findI < 0) findI = 0 } // deselected by click: hit under cursor first, else nearest ahead
  const hits = all ? findScan(q, Infinity) || [] : findHits // the painted list is capped, Replace All is not
  if (findRe) { // F10: regex replace, $1 groups supported (lookbehind across hit edges unsupported: silent no-op)
    let one
    try { one = new RegExp('^(?:' + q + ')$', (findCase ? '' : 'i') + 's') } catch (e) { return }
    const t = getT(), rep = h => t.slice(h.a, h.b).replace(one, r)
    if (all) cm.dispatch({ changes: hits.map(h => ({ from: h.a, to: h.b, insert: rep(h) })) })
    else { const h = findHits[findI], ins = rep(h); cm.dispatch({ changes: { from: h.a, to: h.b, insert: ins }, selection: { anchor: h.a + ins.length } }) }
  } else {
    const h = findHits[findI]
    cm.dispatch(all
      ? { changes: hits.map(x => ({ from: x.a, to: x.b, insert: r })) }
      : { changes: { from: h.a, to: h.b, insert: r }, selection: { anchor: h.a + r.length } })
  }
  markFind() // onEdit recounts anyway, here at once for counter
}
$('fQ').oninput = () => markFind(true)
$('fCase').onclick = () => { findCase = !findCase; $('fCase').classList.toggle('on', findCase); $('fCase').setAttribute('aria-pressed', findCase); markFind(); $('fQ').focus() }
$('fRe').onclick = () => { findRe = !findRe; $('fRe').classList.toggle('on', findRe); $('fRe').setAttribute('aria-pressed', findRe); markFind(); $('fQ').focus() }
$('fPrev').onclick = () => stepFind(-1)
$('fNext').onclick = () => stepFind(1)
$('fRep').onclick = () => doRep(false)
$('fAll').onclick = () => doRep(true)
$('fX').onclick = closeFind
document.querySelector('a[href="#cm"]')?.addEventListener('click', () => setTimeout(() => { try { cm.focus() } catch (e) {} }, 60)) // skip link: keyboard focus into editor, not just scroll
