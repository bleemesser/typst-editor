# web/ – frontend sources

`index.html` (repo root) is **generated** from the files in this directory and not committed. Edit the sources, then rebuild:

```bash
python web/build.py          # writes ../index.html (make dev, make test and the Docker build run it too)
```

The build is a plain concatenation (Python standard library only, no Node). Each line of the form
`@@include css/00-tokens.css@@` in `index.shell.html` is replaced verbatim by that file's content.
Output is byte-identical to a hand-written single file, so the served frontend is still one file.

## Layout

| Path | Content |
|---|---|
| `index.shell.html` | Head, markup (`<body>`), script tags and the include markers |
| `css/NN-*.css` | Stylesheet sections in the order of the include lines in `index.shell.html` (tokens, base, shell, file tree, editor, preview, menus, file actions, popovers, modal, responsive) |
| `js/00-imports.js` … `js/98-format-toolbar.js` | The main `<script type="module">`, split at its existing section boundaries; files are concatenated in the order of the include lines into **one module scope** |
| `js/ui-layer.js` | The second, classic `<script>` (menubar, export menu, rail) |
| `js/features/*.js` | Feature files, appended to the main module in filename order (`@@include-glob`). The sidebar lives here: `nav-shell.js` (rail, panels, project switcher), `navigate.js` (current project, open routing, main document), `file-tree.js` (the tree), `quick-open.js` (Ctrl+P), `welcome.js` (start page and the landing page of a project without a main document) |

## Rules

- The `js/NN-*.js` files share one scope: they are *not* standalone modules. Order matters (the include lines in `index.shell.html`).
- Do not add banner comments that duplicate section names; keep the section comment at the top of each file.
- Next step (planned): turn these into real ES modules with explicit imports.
