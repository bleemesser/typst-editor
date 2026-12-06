#!/usr/bin/env bash
# Build the Typst engine to WebAssembly and vendor it with content-hash names.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
out="$here/target/bindgen"
typst_version=$(cargo metadata --format-version 1 --manifest-path "$here/Cargo.toml" \
    | python3 -c 'import json,sys; print(next(p["version"] for p in json.load(sys.stdin)["packages"] if p["name"] == "typst"))')

cargo build --release --target wasm32-unknown-unknown --manifest-path "$here/Cargo.toml"
rm -rf "$out"
wasm-bindgen --target web --no-typescript --out-dir "$out" \
    "$here/target/wasm32-unknown-unknown/release/typst_editor_wasm.wasm"
if command -v wasm-opt >/dev/null; then
    wasm-opt -O3 --enable-bulk-memory --enable-nontrapping-float-to-int \
        "$out/typst_editor_wasm_bg.wasm" -o "$out/typst_editor_wasm_bg.wasm"
else
    echo "wasm-opt not found: skipping size optimization" >&2
fi

python3 - "$root" "$out" "$typst_version" <<'EOF'
import hashlib, json, sys
from pathlib import Path

root, out, version = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
vendor = root / "vendor"
manifest_path = vendor / "manifest.json"
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
stem = f"typst-editor-wasm-{version}"
names = {}
for key, src, ext in (("typst-editor-wasm", "typst_editor_wasm.js", "js"),
                      ("typst-editor-wasm-bg", "typst_editor_wasm_bg.wasm", "wasm")):
    data = (out / src).read_bytes()
    name = f"{stem}-{hashlib.sha256(data).hexdigest()[:12]}.{ext}"
    old = manifest["entry"].get(key)
    if old and old != name:
        (vendor / old).unlink(missing_ok=True)
        manifest["files"] = [f for f in manifest["files"] if f != old]
    (vendor / name).write_bytes(data)
    manifest["entry"][key] = name
    if name not in manifest["files"]:
        manifest["files"].append(name)
    names[key] = name
manifest["files"].sort()
manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
for key, name in names.items():
    print(f"{key}: /vendor/{name} ({(vendor / name).stat().st_size} bytes)")
EOF
