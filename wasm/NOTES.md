# typst-editor-wasm

This crate builds the Typst engine that the preview worker uses. It compiles, renders pages, and maps between the source and the pages. It uses the official Typst crates directly. To move to a new Typst release, do these steps:

1. Change the Typst crate versions with `cargo add`.
2. Run `make engine`.
3. Set `TYPST_VERSION` in the `Dockerfile` to the same version.

## Build

Run `make engine` from the repository root. It runs `wasm/build.sh` when a source file changed. For the tools that the build needs, see [Building the Typst engine](../docs/development/development.md#building-the-typst-engine).

The script writes two files with content-hash names into `vendor/` and lists them in `vendor/engine.json` under the keys `typst-editor-wasm` (JS glue) and `typst-editor-wasm-bg` (WebAssembly). None of these files is committed. `web/build.py` puts the two URLs into `index.html`, and the server serves the files that `vendor/engine.json` lists.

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
| `set_file(path, Uint8Array)`, `remove_file(path)`, `clear_files()` | Project files. A `.typ` file that is valid UTF-8 is also a source. With the same path, the source is reparsed incrementally. |
| `set_main(path, text)` | Main document. With the same path, the source is reparsed incrementally. |
| `set_package_fetcher(f)` | `f(url)` returns a `Uint8Array`, or the HTTP status of a failed request (0 when the request did not complete), synchronously. Only the `preview` namespace is fetched. Packages, and packages that do not exist, are cached in memory for the life of the module. A network failure is tried again on the next compile. The preview worker remembers a failed URL for 30 seconds and answers it with 0 in that time. |
| `compile()` | `{ ok, pages: [{ w, h, hash }], diagnostics }`. When `ok` is false, `pages` describes the last good document. |
| `render_page(i, pxPerPt)` | `{ width, height, data: Uint8ClampedArray }`, straight RGBA. |
| `page_meta(i)` | `{ texts, links, images }`. A text run is `{ s, x, y, w, size, font, angle, src }`. A link is `{ x0, y0, x1, y1 }` with a `url` or a `dest` of `{ page, x, y }`. An image is `{ x0, y0, x1, y1, id }`. `src` is `[path, offset]` or `null`. |
| `outline()` | `[{ title, depth, page, y, src }]`. The title includes the heading number, as in the PDF outline. |
| `jump_from_click(page, x, y)` | `{ kind: 'file', path, offset }`, `{ kind: 'url', url }`, `{ kind: 'pos', page, x, y }`, or `null`. |
| `jump_from_cursor(path, offset)` | `[{ page, x, y }]`. The result is empty for an unknown path. |
| `pdf()`, `svg_merged()` | Exports of the last good document. |

## Details

- A diagnostic `range` is `[startLine, startCol, endLine, endCol]` (0-based). If the span is detached or the file is not text, `range` is `null`.
- A text run's `y` is its baseline. `w` and `size` include the scale of the enclosing transforms.
- `hash` is `hash128` of the whole page. If anything on the page changes, including the page number, the hash changes.
- The fetcher is global for the module instance, not for each engine.
- Memoized results that 10 compiles did not use are evicted after each compile.
