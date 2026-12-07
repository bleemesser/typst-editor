// --- exact sync from compiler spans: preview click -> source letter, cursor -> paper, scroll link anchors ---
let spSeq = 0, spMemo = null
const spPath = key => tabPath(key).replace(/^\//, '') // tab key -> engine path
function spReady() { // span anchors exist for the document on screen (a suggestion session edits other text: heuristics own it)
  if (!pvWorkerOk || window.changeSession || !pvTexts.length) return false
  for (let i = 0; i < pvTexts.length; i++) { const p = pvTexts[i]; if (p && p.length && p.some(it => it.src)) return true }
  return false
}
function spHere() { // true while the same document, open and tab are on screen
  const doc = docId, epoch = openN, tab = activeFile || ''
  return () => doc === docId && epoch === openN && tab === (activeFile || '')
}
const spNorm = t => String(t || '').normalize('NFKC').toLowerCase()
function spText(key) { // source text of a tab key as the editor holds it
  if (key === (activeFile || '')) return getT()
  if (key === '') return activeFile ? shadow : getT()
  const c = fileCache.get(key)
  try { return c ? new TextDecoder().decode(c.bytes) : '' } catch (e) { return '' }
}
function spTrusted(text, key, at) { // the printed text shows the source word at the span: generated text (a #let body, #lorem, a .bib entry) does not
  const src = spText(key)
  if (!src) return true
  const isW = c => !!c && /[\p{L}\p{N}]/u.test(c)
  let a = at
  if (!isW(src[a]) && src[a] === '#') a++
  let b = a
  while (a > 0 && isW(src[a - 1])) a--
  while (b < src.length && isW(src[b])) b++
  const word = spNorm(src.slice(a, b))
  if (!word) return true // markup or an object (image, shape): the span is all there is
  const out = spNorm(text)
  if (out.includes(word)) return true
  return (out.match(/[\p{L}\p{N}]{3,}/gu) || []).some(w => word.includes(w)) // a hyphenated piece of the source word
}
function spWordAt(t, i) { // word of t around index i (normalized)
  const isW = c => !!c && /[\p{L}\p{N}]/u.test(c)
  let a = Math.max(0, Math.min(t.length, i)), b = a
  while (a > 0 && isW(t[a - 1])) a--
  while (b < t.length && isW(t[b])) b++
  return spNorm(t.slice(a, b))
}
function spClickWord(pi, x, y, cssW, cssH) { // word under a click, estimated inside its text run (null: no run there)
  const items = pvTexts[pi] || []
  if (!items.length) return null
  const vx = x / (cssW || 1) * items[0].vw, vy = y / (cssH || 1) * items[0].vh
  const it = items.find(o => !o.rot && vx >= o.x0 && vx <= o.x0 + (o.w || 0) && Math.abs(vy - o.y) <= (o.h || 10) / 2)
  if (!it) return null
  return spWordAt(it.s, Math.floor((vx - it.x0) / (it.w || 1) * it.s.length))
}
function spWordMatch(clicked, key, at) { // the clicked word is the source word at the span (or a hyphenated piece of it)
  const src = spText(key)
  if (!src || clicked == null) return true
  const word = spWordAt(src, src[at] === '#' ? at + 1 : at)
  if (!word || !clicked) return true // markup or an object (image, shape): the span is all there is
  return word === clicked || (clicked.length >= 2 && word.includes(clicked)) || (word.length >= 3 && clicked.includes(word))
}
async function spClick(pi, x, y, cssW, cssH) { // preview click -> the clicked letter in its file (false: nothing under the click, or generated text)
  const info = pvPageInfo[pi]
  if (!info || !spReady()) return false
  const here = spHere()
  let r = null
  try { r = await pvJob({ cmd: 'jump', page: pi, x: x / (cssW || 1) * info.w, y: y / (cssH || 1) * info.h }) } catch (e) { return false }
  if (!here()) return true // another document or tab took over: the click is spent
  const j = r && r.jump
  if (!j) return false
  if (j.kind === 'file') {
    const key = keyForPath('/' + j.path)
    if (key == null) return false // a package file: nowhere to jump
    if (!spWordMatch(spClickWord(pi, x, y, cssW, cssH), key, j.offset)) return false // generated text: the word alignment finds the call that built it
    return smGo({ key, at: j.offset, call: true })
  }
  if (j.kind === 'url') { if (PV_LINK_SCHEME.test(j.url)) window.open(j.url, '_blank', 'noopener'); return true }
  if (j.kind === 'pos') { pvGotoTarget({ page: j.page, top: ((pvPageInfo[j.page] || info).h) - j.y, left: j.x }); return true }
  return false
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
  pvTexts.forEach((items, pi) => {
    for (const it of items || []) {
      if (!it.src || it.src.key !== key || !/\S/.test(it.s || '')) continue
      const o = { y: it.y, pos: it.src.at, x0: it.x0, x1: it.x0 + (it.w || 0) }
      pages[pi].push(o)
      byPos.push({ pos: o.pos, pi, y: o.y })
    }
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
async function spDest(dest) { // internal link target -> the source of the text printed at the destination
  if (!spReady() || !dest) return false
  const items = pvTexts[dest.page] || [], info = pvPageInfo[dest.page]
  if (!items.length || !info) return false
  const y = dest.top != null ? Math.max(0, (info.h - dest.top) * pvScale) : 0, lx = dest.left != null ? dest.left * pvScale : null
  const dist = it => { // text whose line holds the destination, else the first below it: a location marks the top of its element
    const top = it.y - (it.h || 10) / 2, bot = it.y + (it.h || 10) / 2
    return y >= top - 2 && y <= bot ? 0 : top > y ? top - y : (y - bot) * 3
  }
  const dx = it => lx != null ? Math.abs((it.x0 || 0) - lx) : 0 // the column only breaks ties on the same height
  const cands = items.filter(it => it.src && it.src.key != null && /[\p{L}\p{N}]/u.test(it.s || ''))
  let hit = null, at = 0
  const line = lx != null ? cands.filter(it => dist(it) === 0) : []
  const inside = line.find(it => it.x0 - 2 <= lx && lx <= it.x0 + (it.w || 0)) // the destination sits inside a run: the letter there
  const before = line.filter(it => it.x0 + (it.w || 0) <= lx + 2).sort((a, b) => (b.x0 + b.w) - (a.x0 + a.w))[0] // or right behind a run (a footnote marker): its end
  if (inside) { hit = inside; at = Math.round(Math.max(0, lx - inside.x0) / (inside.w || 1) * inside.s.length) }
  else if (before) { hit = before; at = before.s.length }
  else hit = cands.sort((a, b) => dist(a) - dist(b) || dx(a) - dx(b))[0]
  if (!hit || !spTrusted(hit.s, hit.src.key, hit.src.at)) return false // generated target (a bibliography entry): the word alignment knows its file
  const ok = await smGo({ key: hit.src.key, at: hit.src.at + at, call: true })
  if (ok) { syncEdOff = -$('preview').clientHeight * 0.38; syncEdX = -1 } // destination sits 12% below the preview top: scroll-follow starts there
  return ok
}
