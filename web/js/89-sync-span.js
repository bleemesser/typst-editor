// sync from compiler spans: preview click -> source letter, cursor -> paper, link targets, scroll link anchors
let spSeq = 0, spMemo = null
const spPath = key => tabPath(key).replace(/^\//, '') // tab key -> engine path
function spReady() { // span anchors exist for the document on screen (a suggestion session edits other text)
  if (!pvWorkerOk || window.changeSession || !pvTexts.length) return false
  for (let i = 0; i < pvTexts.length; i++) { const p = pvTexts[i]; if (p && p.length && p.some(it => it.src)) return true }
  return false
}
function spHere() { // true while the same document, open and tab are on screen
  const doc = docId, epoch = openN, tab = activeFile || ''
  return () => doc === docId && epoch === openN && tab === (activeFile || '')
}
function spText(key) { // source text of a tab key as the editor holds it
  if (key === (activeFile || '')) return getT()
  if (key === '') return activeFile ? shadow : getT()
  const c = fileCache.get(key)
  try { return c ? new TextDecoder().decode(c.bytes) : '' } catch (e) { return '' }
}
const spIsW = c => !!c && /[\p{L}\p{N}]/u.test(c)
function spFindWord(t, w, from, to, fold) { // first whole-word hit of w in t[from, to) (-1: none)
  if (!w) return -1
  const hay = fold ? t.toLowerCase() : t, needle = fold ? w.toLowerCase() : w
  for (let p = hay.indexOf(needle, from); p >= 0 && p < to; p = hay.indexOf(needle, p + 1))
    if (!spIsW(t[p - 1]) && !spIsW(t[p + w.length])) return p
  return -1
}
async function spGo(res) { // jump to {key, at}: switch to the file first when it is another tab
  const doc = docId, epoch = openN, key = res.key || ''
  if (key !== (activeFile || '')) {
    try { if (!await switchTab(key)) return false } catch (e) { return false }
    if (doc !== docId || epoch !== openN || (activeFile || '') !== key) return false // a tab clicked meanwhile owns the editor now
  }
  let at = Math.max(0, Math.min(cm.state.doc.length, res.at))
  if (res.call && at > 0 && cm.state.doc.sliceString(at - 1, at) === '#') at-- // a span on a code call starts behind its hash: put the caret before it
  jumpPos(at)
  return true
}
function spBibFiles(key, at) { // data files named by the #bibliography call at `at`: tab keys
  const src = spText(key), m = /^#?bibliography\s*\(/.exec(src.slice(at, at + 40))
  if (!m) return []
  let i = at + m[0].length, depth = 1
  const out = [], dir = spPath(key).split('/').slice(0, -1)
  while (i < src.length && depth > 0) {
    const c = src[i]
    if (c === '(') depth++
    else if (c === ')') depth--
    else if (c === '"') {
      const e = src.indexOf('"', i + 1)
      if (e < 0) break
      const p = src.slice(i + 1, e), parts = p.startsWith('/') ? [] : [...dir]
      for (const seg of p.split('/')) { if (seg === '..') parts.pop(); else if (seg && seg !== '.') parts.push(seg) }
      const k = keyForPath('/' + parts.join('/'))
      if (k != null && k !== '') out.push(k)
      i = e
    }
    i++
  }
  return out
}
function spBibAll() { return [...fileCache.keys()].filter(k => /\.(bib|ya?ml)$/i.test(k)) }
function spBibEntries(t) { // [start, end) of every `@type{key,` entry in a .bib text
  const starts = [...t.matchAll(/^[ \t]*@\w+\s*\{/gm)].map(m => m.index)
  return starts.map((s, k) => [s, starts[k + 1] ?? t.length])
}
function spBibWord(files, word, text) { // clicked bibliography word -> its field in the data file whose entry shares most words with the printed line
  const words = (text.match(/[\p{L}\p{N}]{3,}/gu) || []).map(w => w.toLowerCase())
  let best = null
  for (const key of files) {
    const t = spText(key), low = t.toLowerCase()
    for (const [a, b] of spBibEntries(t)) {
      const body = t.indexOf('\n', a) < 0 ? a : Math.min(b, t.indexOf('\n', a) + 1)
      const at = spFindWord(t, word, body, b, true)
      if (at < 0) continue
      const entry = low.slice(a, b), score = words.filter(w => entry.includes(w)).length
      if (!best || score > best.score) best = { key, at, score }
    }
  }
  return best
}
function spBibKey(files, cite) { // citation key -> the head line of its entry
  for (const key of files) {
    const t = spText(key), m = new RegExp(/^[ \t]*@\w+\s*\{\s*/.source + cite.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*,', 'm').exec(t)
    if (m) return { key, at: m.index + m[0].length - m[0].trimStart().length }
  }
  return null
}
function spGenerated(key, at, g) { // text printed by code: its literal in the source around it, a .bib field, else the code itself
  if (g.call === 'bibliography') {
    const hit = spBibWord(spBibFiles(key, at), g.word, g.text || '')
    if (hit) return { key: hit.key, at: hit.at }
  }
  const src = spText(key), lo = Math.min(g.lo ?? at, g.hi ?? at), hi = Math.max(g.lo ?? at, g.hi ?? at)
  const from = src.lastIndexOf('\n', lo - 1) + 1, e = src.indexOf('\n', hi), to = e < 0 ? src.length : e
  const p = g.word && g.word.length >= 2 ? spFindWord(src, g.word, from, to, false) : -1 // a string argument, a loop value: where it is written
  return { key, at: p >= 0 ? p : at, call: p < 0 }
}
async function spJump(pi, x, y) { // page point (pt) -> {key, at, call} of the source that printed it or of the nearest text (null: nothing)
  let r = null
  try { r = await pvJob({ cmd: 'jump', page: pi, x, y }) } catch (e) { return null }
  const j = r && r.jump
  if (!j) return null
  const key = keyForPath('/' + j.path)
  if (key == null) return null // a package file: nowhere to jump
  return j.generated ? spGenerated(key, j.offset, j.generated) : { key, at: j.offset, call: true }
}
async function spClick(pi, x, y, cssW, cssH) { // preview click -> the clicked letter in its file, or the text nearest to it (false: no text on the page)
  const info = pvPageInfo[pi]
  if (!info || !spReady()) return false
  const here = spHere(), res = await spJump(pi, x / (cssW || 1) * info.w, y / (cssH || 1) * info.h)
  if (!here()) return true // another document or tab took over: the click is spent
  return res ? spGo(res) : false
}
async function spFollow(at, fileTab) { // cursor -> its glyph on paper, centered in the preview (false: no span printed it)
  if (!spReady() || (activeFile && !fileTab)) return false
  const seq = ++spSeq, here = spHere()
  let r = null
  try { r = await pvJob({ cmd: 'cursor', path: spPath(activeFile || ''), offset: at }) } catch (e) { return false }
  if (seq !== spSeq || !here()) return true // a newer cursor move, document or tab owns the preview
  const spots = (r && r.spots) || []
  if (!spots.length) return false
  const pv = $('preview'), pr = pv.getBoundingClientRect(), mid = pv.scrollTop + pv.clientHeight / 2
  let best = null
  for (const sp of spots) { // several copies on paper (a running header): the one nearest the current view
    const cv = pvCanvasList()[sp.page], info = pvPageInfo[sp.page]
    if (!cv || !info) continue
    const cr = cv.getBoundingClientRect(), y = pv.scrollTop + cr.top - pr.top + sp.y / info.h * cr.height
    if (!best || Math.abs(y - mid) < Math.abs(best - mid)) best = y
  }
  if (best == null) return false
  syncMiss = false
  syncEdOff = 0 // the preview centers the cursor target: the reading point is the center again
  syncEdX = -1
  const want = best - pv.clientHeight / 2, dy = want - pv.scrollTop
  if (Math.abs(dy) > 300) smoothScroll(pv, want) // a page jump gets the long in-out handles
  else if (Math.abs(dy) > SYNC_PX) smoothFollow(pv, want) // small steps follow without ever restarting
  return true
}
function spLinkData() { // anchors of the open file per page (scroll link), memo per anchor version and tab
  const key = activeFile || ''
  if (spMemo && spMemo.ver === pvMetaVer && spMemo.key === key && spMemo.n === pvTexts.length) {
    if (spMemo.doc !== cm.state.doc) { spMemo.doc = cm.state.doc; spMemo.lines.clear() } // line numbers move with every edit
    return spMemo
  }
  const pages = pvTexts.map(() => []), byPos = []
  const add = (pi, src, y, x0, x1) => {
    const o = { y, pos: src.at, x0, x1 }
    pages[pi].push(o)
    byPos.push({ pos: o.pos, pi, y })
  }
  pvTexts.forEach((items, pi) => {
    for (const it of items || []) if (it.src && it.src.key === key && /\S/.test(it.s || '')) add(pi, it.src, it.y, it.x0, it.x0 + (it.w || 0))
    for (const b of pvImgs[pi] || []) if (b.src && b.src.key === key) add(pi, b.src, (b.y0 + b.y1) / 2, b.x0, b.x1)
  })
  for (const a of pages) a.sort((p, q) => p.y - q.y)
  byPos.sort((a, b) => a.pos - b.pos || a.pi - b.pi || a.y - b.y)
  return (spMemo = { ver: pvMetaVer, key, n: pvTexts.length, doc: cm.state.doc, pages, byPos, lines: new Map() })
}
function spLineSpot(L, line) { // source line -> {pi, y} of the first glyph it printed
  if (L.lines.has(line)) return L.lines.get(line)
  const doc = cm.state.doc
  let spot = null
  if (line >= 1 && line <= doc.lines) {
    const ln = doc.line(line), a = L.byPos
    let lo = 0, hi = a.length
    while (lo < hi) { const m = (lo + hi) >> 1; if (a[m].pos < ln.from) lo = m + 1; else hi = m }
    if (lo < a.length && a[lo].pos <= ln.to) spot = { pi: a[lo].pi, y: a[lo].y }
  }
  L.lines.set(line, spot)
  return spot
}
function syncAnchor(lines, line) { // source line of the open tab -> {pi, it: {y}} of its first glyph on paper (null: nothing printed)
  const s = spReady() ? spLineSpot(spLinkData(), line) : null
  return s ? { pi: s.pi, it: { y: s.y } } : null
}
function spCite(dest) { // citation key printed in the link that leads to dest (null: not a citation)
  for (let pi = 0; pi < pvLinks.length; pi++) {
    const L = (pvLinks[pi] || []).find(l => l.dest === dest)
    if (!L) continue
    for (const it of pvTexts[pi] || []) {
      if (!it.src || it.src.key == null || it.x0 > L.x1 || it.x0 + (it.w || 0) < L.x0 || it.y < L.y0 || it.y > L.y1) continue
      const t = spText(it.src.key).slice(it.src.at, it.src.at + 200)
      const m = /^@([\p{L}\p{N}_:.-]*[\p{L}\p{N}_])/u.exec(t) || /^#?cite\(\s*<([^>]+)>/.exec(t)
      if (m) return m[1]
    }
    return null
  }
  return null
}
async function spDest(dest) { // internal link -> the source of its target element, a cited .bib entry, else the text at the destination
  if (!spReady() || !dest) return false
  const here = spHere(), src = dest.src && dest.src.key != null ? dest.src : null
  let res = null
  const cite = spCite(dest)
  if (cite) res = spBibKey(src ? spBibFiles(src.key, src.at) : [], cite) || spBibKey(spBibAll(), cite)
  if (!res && src) res = { key: src.key, at: src.at, call: true }
  if (!res) {
    const info = pvPageInfo[dest.page]
    if (!info) return false
    res = await spJump(dest.page, dest.left || 0, dest.top != null ? info.h - dest.top : 0)
    if (!here()) return false
  }
  const ok = !!res && await spGo(res)
  if (ok) { syncEdOff = -$('preview').clientHeight * 0.38; syncEdX = -1 } // destination sits 12% below the preview top: scroll-follow starts there
  return ok
}
