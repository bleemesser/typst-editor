// Patch codemirror-lang-typst in node_modules before the bundle build (npm runs it as prebuild).
import fs from 'node:fs'
import path from 'node:path'

const FILE = path.join(import.meta.dirname, 'node_modules/codemirror-lang-typst/dist/lezer.js')

// a call closed right before the caret (`#set text(size: 11pt)|`) must not indent the next line
// or offer argument completions
const PATCHES = [
  ['    if (delimiter.to < pos && nodeClosed)\n', '    if (delimiter.to <= pos && nodeClosed)\n'],
  ['    if (!args || !parent)\n        return null;\n    let callee = null;\n',
    '    if (!args || !parent || (args.to <= probe && context.state.sliceDoc(args.to - 1, args.to) === ")"))\n        return null;\n    let callee = null;\n'],
]

let src = fs.readFileSync(FILE, 'utf8')
for (const [from, to] of PATCHES) {
  if (src.includes(to)) continue
  if (!src.includes(from)) {
    console.error(`patch-typst: pattern not found in ${FILE}: ${JSON.stringify(from)}`)
    process.exit(1)
  }
  src = src.replace(from, to)
}
fs.writeFileSync(FILE, src)
