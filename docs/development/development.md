# Development

[Back to the documentation index](../README.md)

This page is a short overview. The rules for contributions are in [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Stack

- Backend: Python, FastAPI and uvicorn, a single process with one worker.
- Live sync: Yjs documents on the server through `pycrdt`, over WebSockets.
- Storage: SQLite plus a `files/` directory in `DATA_DIR`.
- Agent access: an MCP server built with FastMCP, mounted at `/mcp`.
- Frontend: one generated `index.html` with CodeMirror. No Node at runtime.
- Typst engine: the official Typst crates, built to WebAssembly from `wasm/`. It compiles and renders the preview in a worker in the browser.

## Local setup

You need Python and a Rust toolchain for the Typst engine (see [Building the Typst engine](#building-the-typst-engine)).

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
make dev      # http://127.0.0.1:8978, data in ./data, registration open
```

`make dev` builds the engine if its sources changed, rebuilds the frontend and runs uvicorn with auto-reload. It sets `REGISTRATION=open` so you can create accounts without an invite code. `make help` lists all targets.

## Make targets

| Target | What it does |
|---|---|
| `make dev` | Build the frontend and run the app with reload. |
| `make test` | Backend tests (`pytest`). |
| `make lint` | `ruff check`. |
| `make typecheck` | `mypy`. |
| `make engine` | Build the Typst engine into `vendor/` when its sources changed. |
| `make web` | Build the engine if needed, then build `index.html` from `web/`. |
| `make i18n-check` | Fail on missing translation keys or hardcoded strings. |
| `make vendor` | Download pinned frontend assets into `vendor/` (needs network). |
| `make e2e` | Browser smoke tests with Playwright. |
| `make check` | Everything CI runs: lint, typecheck, i18n-check, test. |

## Repository layout

| Path | Content |
|---|---|
| `backend/main.py` | App setup: lifespan, middleware, router registration. |
| `backend/routers/` | HTTP and WebSocket endpoints, one module per area. |
| `backend/services/` | Shared logic: access checks, quotas, versions and their Git mirror, proposals, OIDC, and more. |
| `backend/mcp_*.py` | MCP server and its tools. |
| `backend/config.py` | All settings, defaults and parsing. |
| `backend/db.py`, `backend/schema.sql` | Database setup and append-only migrations. |
| `web/` | Frontend sources, see [`web/README.md`](../../web/README.md). |
| `index.html` | Generated frontend, not committed. |
| `cm-build/`, `vendor-cm.js` | CodeMirror bundle and its build. |
| `vendor/` | Pinned third-party assets and fonts served by the app, and the built engine (not committed). |
| `wasm/` | The Typst engine: a Rust crate built to WebAssembly, see [`wasm/NOTES.md`](../../wasm/NOTES.md). |
| `scripts/` | Backup, vendoring and maintenance scripts. |
| `skills/typst-editor/` | Skill for MCP agents. |
| `tests/`, `e2e/` | Backend tests and browser smoke tests. |

## Frontend changes

Edit files under `web/`, then rebuild (`make dev` and `make test` do it for you):

```bash
python web/build.py           # regenerate index.html (not committed)
```

## Tests

```bash
pytest -q                                   # backend tests
pip install -r requirements-e2e.txt && playwright install chromium
pytest e2e -q -n 4                          # browser tests, one test needs internet for a Typst package
```

## Building the Typst engine

The engine is not committed. `make engine` builds it with `wasm/build.sh`, and `make dev`, `make test` and `make e2e` run it for you. The Docker build and CI build it too.

Install these tools once:

```bash
rustup target add wasm32-unknown-unknown
cargo install wasm-bindgen-cli --locked --version 0.2.130   # the wasm-bindgen version in wasm/Cargo.lock
```

If `wasm-opt` from [Binaryen](https://github.com/WebAssembly/binaryen) is on the `PATH`, the build also makes the file about 20% smaller. The script writes two files with content-hash names into `vendor/` and lists them in `vendor/engine.json`. The server reads that file at startup, so restart it after a rebuild.

## Building the image

```bash
docker build -t typst-editor:dev .
```

The Dockerfile builds the Typst engine in its own stage and installs the pinned Typst CLI for `amd64` and `arm64`.

## Maintenance scripts

- [`scripts/backup.py`](../../scripts/backup.py): database and files backup, see [Backups and upgrades](../self-hosting/backup-and-upgrades.md).
- [`scripts/login_token.py`](../../scripts/login_token.py): create, list and revoke persistent `#token=` login links for a user. These links are not exposed in the web UI. Run it with the same `DATA_DIR` as the app.
- [`scripts/reset_password.py`](../../scripts/reset_password.py): set a new password for a locked-out user and sign out all their sessions, see [Installation](../self-hosting/installation.md#forgotten-passwords).
- [`scripts/vendor.py`](../../scripts/vendor.py): refresh pinned frontend assets in `vendor/`.
