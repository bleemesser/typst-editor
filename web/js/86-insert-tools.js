// --- Symbols: search + insert at cursor ---
const SYMS = ('→ ← ↑ ↓ ⇒ ⇐ ⇔ ∀ ∃ ∅ ∈ ∉ ⊂ ⊃ ⊆ ⊇ ∪ ∩ ∧ ∨ ¬ ⊕ ⊗ ⊥ ∥ ∠ ° ′ ″ ∞ ∑ ∏ ∫ √ ∂ ∇ ≈ ≠ ≡ ≤ ≥ ≪ ≫ ± ∓ × ÷ ⋅ ⋆ ★ ☆ ♣ ♦ ♥ ♠ • ◦ ▪ ▲ ► ● ◆ ✓ ✕ ☐ ☑ § ¶ © ® ™ € £ ¥ … – — „ “ ” ‘ ’ « » † ‡ ⌘ ⏎ ⇥ ⎋ α β γ δ ε ζ η θ ι κ λ μ ν ξ π ρ σ τ υ φ χ ψ ω Γ Δ Θ Λ Ξ Π Σ Υ Φ Ψ Ω').split(' ')
const SYN = { pfeil: '→←↑↓⇒⇐⇔', euro: '€', dollar: '$', alpha: 'α', beta: 'β', pi: 'π', summe: '∑', wurzel: '√', unendlich: '∞', kreuz: '✕✓', herz: '♥', stern: '★☆', strich: '–—', anfuhr: '„“”‘’«»', para: '§¶', copyright: '©®™' } // German search keys
function renderSym(q = '') {
  const p = $('symPop'); p.replaceChildren()
  const inp = el('input'); inp.placeholder = t('symbols.searchPh'); inp.value = q; inp.setAttribute('autocomplete', 'off'); inp.setAttribute('aria-label', t('symbols.searchAria'))
  inp.oninput = () => {
    const v = inp.value
    renderSym(v)
    const ni = p.querySelector('input'); ni.focus(); ni.setSelectionRange(v.length, v.length)
  }
  p.appendChild(inp)
  const g = el('div', 'grid')
  const ql = q.toLowerCase()
  SYMS.filter(s => !q || s.includes(q) || (SYN[ql] || '').includes(s)).slice(0, 120).forEach(s => {
    const b = el('button', null, s); b.title = t('symbols.insertSym', { s }); b.setAttribute('aria-label', b.title)
    b.onclick = () => {
      if (!cm.state.facet(EditorView.editable)) return
      const m = cm.state.selection.main
      cm.dispatch({ changes: { from: m.from, to: m.to, insert: s }, selection: { anchor: m.from + s.length } })
      cm.focus()
    }
    g.appendChild(b)
  })
  p.appendChild(g)
}
$('symBtn').onclick = e => {
  e.stopPropagation()
  if (showPop('symPop')) { renderSym(); setTimeout(() => $('symPop').querySelector('input').focus(), 30) }
}
// --- Color: wrap selection with #text(fill: rgb("..")) ---
$('colPick').onchange = () => {
  if (!cm.state.facet(EditorView.editable)) return
  const v = $('colPick').value, m = cm.state.selection.main
  const ins = `#text(fill: rgb("${v}"))[${getT().slice(m.from, m.to) || 'Text'}]`
  cm.dispatch({ changes: { from: m.from, to: m.to, insert: ins }, selection: { anchor: m.from + ins.length } })
  cm.focus()
}
// --- @-mentions: suggest while typing, colored name in card ---
let members = [], mentionAgents = []
async function loadMembers() {
  const doc = docId, epoch = openN
  let next = {}
  try { next = await api('GET', `/api/docs/${doc}/members`) } catch (e) { console.warn(e) }
  if (doc !== docId || epoch !== openN) return
  members = next.members || []
  mentionAgents = next.agents || []
  if (popAnchor != null && !$('pop').contains(document.activeElement)
      && ![...$('pop').querySelectorAll('input')].some(i => i.value.trim())) renderPop() // refresh @-colors, keep drafts untouched
}
function wireMentions(inp) {
  let box = null, at = 0
  const close = () => { if (box) { box.remove(); box = null } }
  const pick = n => {
    const s = inp.selectionStart
    inp.value = inp.value.slice(0, s).replace(/@[\w-]*$/, () => '@' + n + ' ') + inp.value.slice(s)
    inp.focus(); close()
  }
  const mark = i => { at = (i + box.children.length) % box.children.length; [...box.children].forEach((b, j) => b.classList.toggle('on', j === at)) }
  inp.addEventListener('input', () => {
    close()
    const m = inp.value.slice(0, inp.selectionStart).match(/@([\w-]*)$/)
    if (!m) return
    const q = m[1].toLowerCase()
    const list = members.filter(n => n.toLowerCase().startsWith(q) && n !== user).map(n => ({ label: '@' + n, value: n }))
    for (const { name, owner } of mentionAgents) {
      if (name.toLowerCase().startsWith(q) || owner.toLowerCase().startsWith(q)) list.push({ label: agentLabel(name, owner), value: `[${name}](${owner})` })
    }
    if (!list.length) return
    box = el('div', 'mbox')
    list.slice(0, 8).forEach(({ label, value }) => {
      const b = el('button', null, label)
      b.value = value
      b.onmousedown = e => { e.preventDefault(); pick(value) }
      box.appendChild(b)
    })
    inp.parentNode.appendChild(box); mark(0)
    const r = inp.getBoundingClientRect() // fixed: the comment popover scrolls and would clip an absolute list
    const below = r.bottom + 4 + box.offsetHeight <= innerHeight
    box.style.left = Math.max(8, Math.min(r.left, innerWidth - box.offsetWidth - 8)) + 'px'
    box.style.top = Math.max(8, below ? r.bottom + 4 : r.top - 4 - box.offsetHeight) + 'px'
  })
  inp.addEventListener('blur', () => setTimeout(close, 200))
  inp.addEventListener('keydown', e => { // registered before the field's own Enter/Escape handler, so an open list wins
    if (!box) return
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') mark(at + (e.key === 'ArrowDown' ? 1 : -1))
    else if (e.key === 'Enter' || e.key === 'Tab') pick(box.children[at].value)
    else if (e.key === 'Escape') close()
    else return
    e.preventDefault(); e.stopImmediatePropagation()
  })
}
function richText(text) { // @-names colored, rest text (no user HTML)
  const p = el('p', 'tx')
  text.split(/(@\[[^\]\n]+\]\([\w-]+\)|@[A-Za-z0-9_-]+)/g).forEach(part => {
    const agent = part.match(/^@\[([^\]]+)\]\(([\w-]+)\)$/)
    if (agent) {
      p.appendChild(el('b', null, '@' + agentLabel(agent[1], agent[2])))
    } else if (/^@[A-Za-z0-9_-]+$/.test(part) && members.includes(part.slice(1))) {
      const b = el('b', null, part)
      b.style.color = colOf(part.slice(1))
      p.appendChild(b)
    } else p.appendChild(document.createTextNode(part))
  })
  return p
}
