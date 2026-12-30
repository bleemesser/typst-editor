import errno
import shutil

import pytest
from fastapi import HTTPException

from backend import render


def test_missing_compiler_never_runs_local_typst(monkeypatch, tmp_path):
    monkeypatch.setattr(render, "TYPST_SOCKET", str(tmp_path / "missing.sock"))
    monkeypatch.setattr(render, "COMPILER_ASSETS", tmp_path)
    monkeypatch.setenv("FONTS_DIR", str(tmp_path / "empty"))
    monkeypatch.setattr(render, "_TYPST_TAG", None)
    monkeypatch.setattr(render, "_CHECKS", {})
    monkeypatch.setattr(render.subprocess, "run", lambda *a, **kw: pytest.fail("local Typst invocation"))

    assert render._typst_tag() == "unknown"
    for compile_doc, args in [
        (render._compile_pngs, ("1",)),
        (render._compile_export_doc, ("pdf",)),
        (render.check_source, ()),
    ]:
        with pytest.raises(HTTPException) as exc:
            compile_doc("Hello", [], *args)
        assert exc.value.status_code == 503

    payload, mime, _ = render._compile_export_doc("Hello", [], "zip")
    assert mime == "application/zip" and payload.startswith(b"PK")


def test_compiler_assets_preserve_packages_and_track_server_fonts(monkeypatch, tmp_path):
    data = tmp_path / "data"
    assets = tmp_path / "assets"
    assets.mkdir()
    monkeypatch.setattr(render, "COMPILER_ASSETS", assets)
    monkeypatch.setattr(render, "_files_dir", lambda: data / "files")
    package = data / "typst-cache/preview/example/0.1.0"
    package.mkdir(parents=True)
    (package / "lib.typ").write_text("Hello")
    (data / "app.db").write_bytes(b"private")
    source = data / "example.ttf"
    source.write_bytes(b"font")
    fonts = [render.fonts_svc.ServerFont("abc", source, 4, ("Example",), "font/ttf")]
    monkeypatch.setattr(render.fonts_svc, "list_server_fonts", lambda: fonts)
    render._sync_compiler_assets()
    assert (assets / "fonts/abc.ttf").read_bytes() == b"font"
    fonts.clear()
    render._sync_compiler_assets()
    assert not list((assets / "fonts").iterdir())
    assert (assets / "packages/preview/example/0.1.0/lib.typ").read_text() == "Hello"
    assert not list(assets.rglob("app.db"))


def test_full_cache_keeps_other_packages_and_does_not_retry_each_compile(monkeypatch, tmp_path, caplog):
    legacy = tmp_path / "preview"
    for name in ("large", "small"):
        (legacy / name / "1.0.0").mkdir(parents=True)
    monkeypatch.setattr(render, "COMPILER_ASSETS", tmp_path)
    copytree = shutil.copytree

    def copy_package(source, target, **kwargs):
        if source.parent.name == "large":
            raise OSError(errno.ENOSPC, "no space")
        return copytree(source, target, **kwargs)

    monkeypatch.setattr(shutil, "copytree", copy_package)
    render._seed_packages(legacy)
    render._seed_packages(legacy)
    assert caplog.text.count("no space") == 1
    assert (tmp_path / "packages/preview/small/1.0.0").is_dir()
    assert not (tmp_path / "packages/preview/large/1.0.0").exists()
