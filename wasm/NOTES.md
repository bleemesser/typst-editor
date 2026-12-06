# typst-editor-wasm

This crate builds the Typst engine that the preview worker uses. It compiles, renders pages, and maps between the source and the pages. It uses the official Typst crates directly. To move to a new Typst release, do these steps:

1. Change the Typst crate versions with `cargo add`.
2. Run `wasm/build.sh`.
3. Set `TYPST_VERSION` in the `Dockerfile` to the same version.

## Build

Run `wasm/build.sh`. It needs the `wasm32-unknown-unknown` target and `wasm-bindgen-cli` with the same version as the `wasm-bindgen` crate. If `wasm-opt` is on the `PATH`, the script also runs it. The script writes two files with content-hash names into `vendor/` and records them in `vendor/manifest.json` under the keys `typst-editor-wasm` (JS glue) and `typst-editor-wasm-bg` (WebAssembly).

`scripts/vendor.py` (without `--check`) removes every vendor file that it did not download itself. If you run it, run `wasm/build.sh` again afterwards.

The server reads `vendor/manifest.json` at startup. After a rebuild, restart it, or it does not serve the new files.

## Loading

The glue is an ES module (`--target web`). The file names are hashed, so give the WebAssembly URL to the init function:

```js
const mod = await import('/vendor/typst-editor-wasm-<ver>-<hash>.js')
await mod.default({ module_or_path: '/vendor/typst-editor-wasm-<ver>-<hash>.wasm' })
const engine = new mod.Engine()
```

## API

- Coordinates are in points, with the origin at the top left of the page.
- Pages are 0-based.
- Offsets and columns are UTF-16 code units.
- Paths are project paths without a leading slash. Files inside a package are named `@preview/name:1.2.3/path.typ`.
- Methods that need a document throw `Error("no document")` before the first successful compile.

| Method | Result |
|---|---|
| `set_fonts(Array<Uint8Array>)` | Replaces all fonts. |
| `set_file(path, Uint8Array)`, `remove_file(path)`, `clear_files()` | Project files. A `.typ` file that is valid UTF-8 is also a source. |
| `set_main(path, text)` | Main document. With the same path, the source is reparsed incrementally. |
| `set_package_fetcher(f)` | `f(url)` returns `Uint8Array` or `null`, synchronously. Packages are cached in memory for the life of the module. |
| `compile()` | `{ ok, pages: [{ w, h, hash }], diagnostics }`. When `ok` is false, `pages` describes the last good document. |
| `render_page(i, pxPerPt)` | `{ width, height, data: Uint8ClampedArray }`, straight RGBA. |
| `page_meta(i)` | `{ texts, links, images }` as in the contract. `src` is `[path, offset]` or `null`. |
| `outline()` | `[{ title, depth, page, y, src }]`. The title includes the heading number, as in the PDF outline. |
| `jump_from_click(page, x, y)` | `{ kind: 'file', path, offset }`, `{ kind: 'url', url }`, `{ kind: 'pos', page, x, y }`, or `null`. |
| `jump_from_cursor(path, offset)` | `[{ page, x, y }]`. The result is empty for an unknown path. |
| `pdf()`, `svg(i)`, `svg_merged()` | Exports of the last good document. |
| `reset()` | Clears the memo caches and the document. |

## Details

- A diagnostic `range` is `[startLine, startCol, endLine, endCol]` (0-based). If the span is detached or the file is not text, `range` is `null`.
- A text run's `y` is its baseline. `w` and `size` include the scale of the enclosing transforms.
- `hash` is `hash128` of the whole page. If anything on the page changes, including the page number, the hash changes.
- The fetcher is global for the module instance, not for each engine.
- Memoized results that 10 compiles did not use are evicted after each compile.
