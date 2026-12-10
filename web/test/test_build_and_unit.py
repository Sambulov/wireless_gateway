"""Одна команда на всё: pytest запускает и node-тесты логики, и сверку сборки.

- node --test test/unit — логика страниц без браузера (нет node — пропуск);
- web/build.py --check — main/flash_data совпадает со сборкой web/src: правка,
  сделанная прямо в flash_data, или забытая сборка — красный тест.
"""
import pathlib
import shutil
import subprocess
import sys

import pytest

WEB = pathlib.Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="нет node")
def test_node_unit():
    files = sorted(str(p) for p in (WEB / "test" / "unit").glob("*.test.js"))
    r = subprocess.run([NODE, "--test", *files], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def test_flash_data_is_built_from_src():
    r = subprocess.run([sys.executable, str(WEB / "build.py"), "--check"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


# ── сама сборка (на временных исходниках) ────────────────────────────────────

def load_build(tmp_path, monkeypatch, files, page_spec):
    import importlib.util
    spec = importlib.util.spec_from_file_location("web_build", WEB / "build.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    src = tmp_path / "src" / "p"
    for name, text in files.items():
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(b, "SRC", tmp_path / "src")
    monkeypatch.setattr(b, "PAGES", {"p": page_spec})
    return b


def test_build_strips_marked_lines_and_replaces_dir(tmp_path, monkeypatch):
    b = load_build(tmp_path, monkeypatch,
                   {"a.js": "const A = 1;\nmodule.exports = { A };   // @build-strip\n", "i.html": "x"},
                   {"s.js": ["a.js"], "copy": ["i.html"]})
    out = tmp_path / "out"
    (out / "p").mkdir(parents=True)
    (out / "p" / ".stale.swp").write_text("old")
    b.build(out)
    assert sorted(f.name for f in (out / "p").iterdir()) == ["i.html", "s.js"]
    assert "module.exports" not in (out / "p" / "s.js").read_text()
    assert [f.name for f in out.iterdir()] == ["p"]          # временных каталогов не осталось


def test_build_fails_on_unstripped_require_and_keeps_old(tmp_path, monkeypatch):
    b = load_build(tmp_path, monkeypatch, {"a.js": "const { X } = require('./x.js');\n"},
                   {"s.js": ["a.js"]})
    out = tmp_path / "out"
    (out / "p").mkdir(parents=True)
    (out / "p" / "s.js").write_text("old")
    with pytest.raises(b.BuildError, match="require"):
        b.build(out)
    assert (out / "p" / "s.js").read_text() == "old"         # упавшая сборка ничего не испортила


def test_build_fails_on_copy_name_clash(tmp_path, monkeypatch):
    b = load_build(tmp_path, monkeypatch, {"x/f.js": "1", "y/f.js": "2"},
                   {"copy": ["x/f.js", "y/f.js"]})
    with pytest.raises(b.BuildError, match="f.js"):
        b.build(tmp_path / "out")
