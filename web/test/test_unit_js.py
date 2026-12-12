"""pytest запускает и node-тесты логики страниц (test/unit) — модули берутся
прямо из main/flash_data, без браузера. Нет node — пропуск."""
import pathlib
import shutil
import subprocess

import pytest

WEB = pathlib.Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="нет node")
def test_node_unit():
    files = sorted(str(p) for p in (WEB / "test" / "unit").glob("*.test.js"))
    r = subprocess.run([NODE, "--test", *files], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
