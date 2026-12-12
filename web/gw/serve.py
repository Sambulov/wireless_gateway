#!/usr/bin/env python3
"""Страницы прибора без ESP: статика + шлюз-посредник, отвечающий данными фаззинга.

    web/.venv/bin/python -m gw.serve            (из каталога web/)
    → http://127.0.0.1:8080/ — главная, на ней все страницы

Прибора нет: на любой запрос — ответ генератора gw/fuzz.py (кроме sys.files —
настоящий список файлов --root, чтобы главная показывала страницы), а раз в
--interval секунд — кадр по каждому FID, который страница вызывала. Тот же
--seed — те же данные. --noise 0 — только ответы по форме API.

Страницы без ?gw= идут на порт 8081, если открыты с 8080 (так сделано под
QEMU), поэтому шлюз слушает оба порта.
"""
import argparse
import asyncio
import pathlib

from .files import sys_files
from .fuzz import FuzzGateway
from .gateway import TestGateway

ROOT = pathlib.Path(__file__).resolve().parents[2]


async def run(opts):
    gw = TestGateway(opts.root, host=opts.host, port=opts.port, extra_ports=(opts.port + 1,))
    await gw.start()
    # Кадры без запроса — только приём: случайная рассылка настроек порта
    # (uartN.config) для терминала — смена настроек другим клиентом, и он рвёт
    # сеанс через 3 с после подключения. Её проверяет e2e, а не ручной просмотр.
    FuzzGateway(gw, seed=opts.seed, noise=opts.noise, interval=opts.interval,
                feeds=lambda fid: fid.endswith(".rx")).install()
    gw.route("sys.files", sys_files)
    # без ?gw страница идёт на 8081, только если открыта с 8080 — иначе подскажем
    hint = "" if opts.port == 8080 else f"   страницы открывать так: {gw.url()}"
    print(f"gw: http://{opts.host}:{opts.port}/  WS /api на :{opts.port} и :{opts.port + 1}"
          f"  fuzz: seed={opts.seed} noise={opts.noise} кадры раз в {opts.interval} с{hint}",
          flush=True)
    await asyncio.Event().wait()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 — открыть с другой машины")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--root", type=pathlib.Path, default=ROOT / "main" / "flash_data")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--noise", type=float, default=0.2, help="доля ответов не по форме API")
    ap.add_argument("--interval", type=float, default=0.5, help="секунд между кадрами без запроса")
    opts = ap.parse_args()
    try:
        asyncio.run(run(opts))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
