const assert = require('node:assert/strict')
const { test } = require('node:test')
const { readFileSync } = require('node:fs')
const vm = require('node:vm')

const changes = readFileSync('web/js/features/changes.js', 'utf8')
const sync = readFileSync('web/js/40-editor-sync.js', 'utf8')
const c = vm.createContext({})
vm.runInContext(changes.slice(0, changes.indexOf('// url:')), c)
vm.runInContext(sync.slice(sync.indexOf('function diffSpan'), sync.indexOf('const diffMap')), c)
vm.runInContext(readFileSync('web/js/features/text-diff.js', 'utf8'), c)

function apply(a, list) {
  let out = '', pos = 0
  for (const ch of list) { assert.ok(ch.from >= pos && ch.to >= ch.from && ch.to <= a.length); out += a.slice(pos, ch.from) + ch.insert; pos = ch.to }
  return out + a.slice(pos)
}

test('minimalChanges rebuilds the target and touches only changed lines', () => {
  const a = 'one\ntwo\nthree\nfour', b = 'one\nTWO\nthree\nfour'
  const list = JSON.parse(JSON.stringify(c.minimalChanges(a, b)))
  assert.deepEqual(list, [{ from: 4, to: 7, insert: 'TWO' }])
  assert.equal(apply(a, list), b)
})

test('minimalChanges handles appends, removals and edges', () => {
  const cases = [['x', 'x\ny'], ['x\ny', 'x'], ['', 'abc'], ['abc', ''], ['a\n', 'a'], ['a', 'a\n'], ['\n\n', '\n'], ['a\nb\nc\n', 'c\nb\na\n'], ['same', 'same']]
  for (const [a, b] of cases) assert.equal(apply(a, c.minimalChanges(a, b)), b, JSON.stringify([a, b]))
})

test('minimalChanges keeps unchanged lines out of every change', () => {
  const a = '#set text(size: 11pt)\n#let x=1\nbody\n#let  y = 2\n', b = '#set text(size: 11pt)\n#let x = 1\nbody\n#let y = 2\n'
  const list = c.minimalChanges(a, b)
  assert.equal(apply(a, list), b)
  for (const ch of list) assert.ok(!a.slice(ch.from, ch.to).includes('body'))
})

test('minimalChanges survives random edits', () => {
  let seed = 7
  const rnd = n => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n }
  const pick = () => 'ab\n'[rnd(3)]
  for (let i = 0; i < 500; i++) {
    const a = Array.from({ length: rnd(12) }, pick).join(''), b = Array.from({ length: rnd(12) }, pick).join('')
    assert.equal(apply(a, c.minimalChanges(a, b)), b, JSON.stringify([a, b]))
  }
})
