// --- Minimal change set from one text to another (format, CSV grid): untouched text keeps its Y items ---
function minimalChanges(a, b) { // sorted [{from, to, insert}] in `a` coordinates
  if (a === b) return []
  const out = []
  let ia = 0, ib = 0, ra = 0, rb = 0
  const flush = () => {
    if (!ra && !rb) return
    let from = ia, to = ia + ra, nFrom = ib, nTo = ib + rb
    if (to > a.length || nTo > b.length) { // run reaches the end: take the separator before it, not after
      if (ia > 0) { from--; to--; nFrom--; nTo-- } else { to = a.length; nTo = b.length }
    }
    const old = a.slice(from, to), nu = b.slice(nFrom, nTo), { a: pre, b: suf } = diffSpan(old, nu)
    if (pre + suf < old.length || pre + suf < nu.length) out.push({ from: from + pre, to: to - suf, insert: nu.slice(pre, nu.length - suf) })
    ia += ra; ib += rb; ra = rb = 0
  }
  for (const o of lineOps(a, b)) {
    if (o.k === ' ') { flush(); ia += o.s.length + 1; ib += o.s.length + 1 }
    else if (o.k === 'a') ra += o.s.length + 1
    else rb += o.s.length + 1
  }
  flush()
  return out
}
