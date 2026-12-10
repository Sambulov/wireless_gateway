#!/usr/bin/env python3
"""Сборка страниц из web/src в main/flash_data — то, что ляжет в LittleFS.

Исходники — модули (логика отдельно от DOM и WebSocket, проверяется в node);
прибору же лишний HTTP-запрос дорог (httpd однопоточный), поэтому модули
страницы склеиваются в один script.js. Строки с пометкой «@build-strip»
(require/module.exports для node) в сборку не попадают.

Каталог страницы в flash_data — целиком результат сборки: лишние файлы в нём
(редакторские .swp и т. п.) удаляются. Сборка атомарна: страница собирается
рядом и подменяет старую целиком.

    python3 web/build.py            собрать
    python3 web/build.py --check    сборка совпадает с flash_data (для тестов)
"""
import argparse
import filecmp
import pathlib
import shutil
import sys
import tempfile

WEB = pathlib.Path(__file__).resolve().parent
ROOT = WEB.parent
SRC = WEB / "src"
OUT = ROOT / "main" / "flash_data"

# страница → (склеиваемые модули по порядку, копируемые как есть файлы)
PAGES = {
    "terminal": {
        "script.js": ["gateway_url.js", "uart_settings.js", "rx_frame.js", "tx_queue.js", "session.js",
                      "view_dom.js", "page.js"],
        "copy": ["index.html", "vendor/xterm.js", "vendor/xterm.css", "vendor/xterm-addon-fit.js"],
    },
}

HEADER = ("/* СОБРАНО web/build.py из web/src/{page}/ — не править здесь: правка\n"
          " * пропадёт при следующей сборке. Модули: {mods}. */\n")


class BuildError(Exception):
    pass


def bundle(page, mods):
    parts = [HEADER.format(page=page, mods=", ".join(mods))]
    for m in mods:
        lines = (SRC / page / m).read_text(encoding="utf-8").splitlines(keepends=True)
        parts.append(f"\n/* ── {m} ── */\n")
        parts.extend(l for l in lines if "@build-strip" not in l)
    out = "".join(parts)
    # забытая пометка @build-strip: в браузере require/module нет — страница мертва
    for bad in ("require(", "module.exports"):
        if bad in out:
            raise BuildError(f"{page}: в сборке осталось «{bad}» — нет пометки @build-strip")
    return out


def build_page(page, spec, out):
    out.mkdir(parents=True)
    for name, mods in spec.items():
        if name != "copy":
            (out / name).write_text(bundle(page, mods), encoding="utf-8")
    for rel in spec.get("copy", []):
        dst = out / pathlib.Path(rel).name
        if dst.exists():
            raise BuildError(f"{page}: два файла с именем {dst.name}")
        shutil.copyfile(SRC / page / rel, dst)


def build(out_root):
    """Каждая страница собирается во временный каталог рядом и подменяет
    старую целиком: упавшая сборка не оставит в образе полупустую страницу."""
    out_root.mkdir(parents=True, exist_ok=True)
    for page, spec in PAGES.items():
        with tempfile.TemporaryDirectory(dir=out_root, prefix=f".{page}.") as tmp:
            new = pathlib.Path(tmp) / page
            build_page(page, spec, new)
            dst = out_root / page
            old = pathlib.Path(tmp) / "old"
            if dst.exists():
                dst.rename(old)
            new.rename(dst)


def diff(a, b):
    """Файлы, которые различаются между каталогами (рекурсивно). Ничего не
    игнорируем: любой лишний файл в flash_data уйдёт в образ."""
    c = filecmp.dircmp(a, b, ignore=[])
    bad = [f"{a.name}/{n}" for n in c.left_only + c.right_only + c.diff_files + c.funny_files]
    # dircmp сравнивает по stat — перепроверим содержимое
    for n in c.same_files:
        if (a / n).read_bytes() != (b / n).read_bytes():
            bad.append(f"{a.name}/{n}")
    for sub in c.common_dirs:
        bad += diff(a / sub, b / sub)
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="не писать, а сверить с flash_data")
    opts = ap.parse_args()
    try:
        if not opts.check:
            build(OUT)
            print("собрано:", ", ".join(f"main/flash_data/{p}/" for p in PAGES))
            return 0
        with tempfile.TemporaryDirectory() as tmp:
            build(pathlib.Path(tmp))
            bad = []
            for p in PAGES:
                if not (OUT / p).is_dir():
                    bad.append(f"{p}/ — каталога нет")
                else:
                    bad += diff(pathlib.Path(tmp) / p, OUT / p)
    except BuildError as e:
        print("сборка не удалась:", e)
        return 2
    if bad:
        print("flash_data не совпадает со сборкой web/src (python3 web/build.py):", *bad, sep="\n  ")
        return 1
    print("flash_data совпадает со сборкой")
    return 0


if __name__ == "__main__":
    sys.exit(main())
