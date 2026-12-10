#!/usr/bin/env python3
"""Страницы прибора без ESP: статика + шлюз-посредник с симуляторами приборов.

    web/.venv/bin/python -m gw.serve            (из каталога web/)
    → http://127.0.0.1:8080/terminal/

Страницы без ?gw= идут на порт 8081, если открыты с 8080 (так сделано под
QEMU), поэтому шлюз слушает оба порта. На портах по умолчанию: uart0 — петля
(что отправили, то и пришло), uart1 — СУТО S111, uart2 — Innovert.

Фаззинг вручную: --uart2 fuzz — прибора на uart2 нет, ответы Modbus и приём
(раз в --fuzz-interval секунд) — от генератора. Тот же --fuzz-seed — та же
последовательность.
"""
import argparse
import asyncio
import pathlib

from .gateway import TestGateway
from .sim import DeviceSim

ROOT = pathlib.Path(__file__).resolve().parents[2]
KINDS = ("innovert", "s111", "loop", "fuzz")


async def run(opts):
    gw = TestGateway(opts.root, host=opts.host, port=opts.port, extra_ports=(opts.port + 1,))
    await gw.start()
    DeviceSim(gw, uart0=opts.uart0, uart1=opts.uart1, uart2=opts.uart2, addr=opts.addr,
              latency_ms=opts.latency_ms, drop=opts.drop, fuzz_seed=opts.fuzz_seed,
              fuzz_interval=opts.fuzz_interval).install(catch_all=True)
    # без ?gw страница идёт на 8081, только если открыта с 8080 — иначе подскажем
    hint = "" if opts.port == 8080 else f"   страницы открывать так: {gw.url('terminal/')}"
    print(f"gw: http://{opts.host}:{opts.port}/  WS /api на :{opts.port} и :{opts.port + 1}"
          f"  uart0={opts.uart0} uart1={opts.uart1} uart2={opts.uart2}{hint}", flush=True)
    if "fuzz" in (opts.uart0, opts.uart1, opts.uart2):
        print(f"fuzz: seed={opts.fuzz_seed}, приём раз в {opts.fuzz_interval} с", flush=True)
    await asyncio.Event().wait()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 — открыть с другой машины")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--root", type=pathlib.Path, default=ROOT / "main" / "flash_data")
    ap.add_argument("--uart0", choices=KINDS, default="loop")
    ap.add_argument("--uart1", choices=KINDS, default="s111")
    ap.add_argument("--uart2", choices=KINDS, default="innovert")
    ap.add_argument("--addr", type=int, default=1, help="адрес Modbus приборов")
    ap.add_argument("--latency-ms", type=float, default=0.0)
    ap.add_argument("--drop", type=float, default=0.0, help="доля потерянных ответов прибора")
    ap.add_argument("--fuzz-seed", type=int, default=0)
    ap.add_argument("--fuzz-interval", type=float, default=0.5, help="секунд между входами")
    opts = ap.parse_args()
    try:
        asyncio.run(run(opts))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
