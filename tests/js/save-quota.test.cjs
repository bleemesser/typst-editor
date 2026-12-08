const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')

test('the quota message blocks and unblocks the save status for the open provider only', () => {
  const src = fs.readFileSync('web/js/40-editor-sync.js', 'utf8')
  const save = { textContent: 'Saved', title: '', classList: { on: false, toggle(_c, v) { this.on = v } } }
  const c = vm.createContext({ $: () => save, t: k => k })
  vm.runInContext(src.slice(src.indexOf('const Y_MSG_QUOTA')) + '\nthis.blocked = () => saveBlocked', c)
  const pp = { messageHandlers: [] }
  c.prov = pp
  vm.runInContext('prov = this.prov', c)
  c.watchSaveQuota(pp)
  pp.messageHandlers[4](null, { arr: [1], pos: 0 })
  assert.equal(c.blocked(), true)
  assert.equal(save.textContent, 'docs.saveBlockedQuota')
  assert.equal(save.classList.on, true)
  pp.messageHandlers[4](null, { arr: [0], pos: 0 })
  assert.equal(c.blocked(), false)
  assert.equal(save.textContent, 'docs.saved')
  const old = { messageHandlers: [] }
  c.watchSaveQuota(old)
  old.messageHandlers[4](null, { arr: [1], pos: 0 }) // a replaced provider changes nothing
  assert.equal(c.blocked(), false)
})
