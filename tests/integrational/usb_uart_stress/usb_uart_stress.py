#!/usr/bin/env python3
"""Стресс-тест USB-UART адаптера: отправленное должно вернуться без изменений.

Адаптер с выводами TXD/RXD — петля: TX соединён с RX, больше ничего.

    python3 usb_uart_stress.py /dev/ttyUSB0            # минута
    python3 usb_uart_stress.py /dev/ttyUSB0 -t 1800    # полчаса

Адаптер RS-485 — эхо через шлюз: A к A, B к B (НЕ A с B). Тест сам включает
эхо uart2 по WebSocket и в конце возвращает настройки порта; Wi-Fi до платы
нужен только в эти два момента.

    python3 usb_uart_stress.py /dev/ttyUSB0 -t 1800 --rs485 192.168.4.1

Нагрузки идут по очереди, по 10 с. В петле:
  кадры  — 8 байт раз в 11 мс, как опрос Modbus;
  поток  — блоки по 1 КБ без пауз, линия занята в обе стороны.
По RS-485 пара проводов одна, поэтому вместо потока — длинные кадры, 100 байт.

Отправленное сверяется с принятым побайтно. Если порт замолчал, тест
переоткрывает его: ожил — встал драйвер или USB, не ожил — нет петли или
адаптера (по RS-485 — нет линии или эха платы). Сообщения ядра об адаптере печатаются в конце.

Код возврата: 0 — без ошибок, 1 — были ошибки, 2 — тест не начался.
"""
import argparse
import asyncio
import glob
import json
import os
import random
import re
import subprocess
import sys
import termios
import time
from datetime import datetime

import serial

FRAME_SIZE, FRAME_PERIOD_S = 8, 0.011
# Эхо шлюза отвечает, как только в приёмнике 120 байт, не дожидаясь конца кадра:
# кадр длиннее столкнулся бы на линии с собственным эхом.
LONG_FRAME_SIZE = 100
BLOCK_SIZE = 1024
BLOCKS_IN_FLIGHT = 2      # вместе меньше приёмного буфера tty (4 КБ)
PHASE_S = 10
REPLY_MARGIN_S = 0.5
MAX_DEAD_REOPENS = 3
# termios.error — не OSError: его бросает сброс буфера у пропавшего адаптера.
PORT_ERRORS = (serial.SerialException, OSError, termios.error)
KERNEL_RE = re.compile(r"ttyUSB|ttyACM|clear tt|usb \S+: .*(disconnect|reset|error)", re.I)


def log(text):
    print(f"[{datetime.now():%H:%M:%S.%f}"[:-3] + f"] {text}", flush=True)


def port_users(port):
    """PID других процессов, держащих порт: чужое чтение забирало бы байты."""
    real, users = os.path.realpath(port), set()
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.path.realpath(fd) == real:
                users.add(int(fd.split("/")[2]))
        except OSError:
            pass
    return sorted(users - {os.getpid()})


def kernel_messages(since):
    try:
        out = subprocess.run(
            ["journalctl", "-k", "--no-pager", "-o", "short-precise", "--since", f"@{since:.0f}"],
            capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line for line in out.splitlines() if KERNEL_RE.search(line)]


async def _board_session(url, calls):
    import aiohttp      # нужен только режиму --rs485

    replies = []
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(url) as ws:
            for sid, (fid, arg) in enumerate(calls, 1):
                await ws.send_str(json.dumps({"FID": fid, "SID": sid, "ARG": arg}))
                while True:
                    msg = await ws.receive()
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        raise OSError(f"{fid}: соединение закрыто")
                    reply = json.loads(msg.data)
                    # рассылки (без SID) и чужие ответы пропускаем
                    if reply.get("FID") == fid and int(str(reply.get("SID", 0)), 0) == sid:
                        break
                if not isinstance(reply.get("ARG"), dict):
                    raise OSError(f"{fid}: отказ {reply.get('STA')}")
                replies.append(reply["ARG"])
    return replies


class BoardEcho:
    """Эхо uart2 шлюза на время теста."""

    def __init__(self, host, baud):
        self.url = f"ws://{host if ':' in host else host + ':81'}/api"
        self.baud = baud
        self.saved = None

    def _call(self, *calls):
        async def limited():
            return await asyncio.wait_for(_board_session(self.url, calls), 10)
        return asyncio.run(limited())

    def on(self):
        self.saved = self._call(("uart2.config", {}))[0]
        want = {"BR": self.baud, "WL": 8, "PAR": 0, "SB": 1, "MODE": 1}
        config, echo = self._call(("uart2.config", want), ("uart2.echo", {"E": 1}))
        if (config.get("BR"), config.get("MODE"), echo.get("E")) != (self.baud, 1, 1):
            raise OSError(f"плата не приняла настройки: {config} {echo}")

    def off(self):
        back = {k: self.saved[k] for k in ("BR", "WL", "PAR", "SB", "MODE") if k in self.saved}
        self._call(("uart2.echo", {"E": 0}), ("uart2.config", back))


class EchoStress:
    def __init__(self, port, baud, margin=REPLY_MARGIN_S, rs485=False):
        self.port, self.baud, self.margin, self.rs485 = port, baud, margin, rs485
        self.rng = random.Random(1)
        self.ser = None
        self.sent = self.received = self.exchanges = 0
        self.lost = self.corrupted = self.stalls = self.port_errors = 0
        self.max_reply_ms = 0.0
        self.dead = False

    @property
    def errors(self):
        return self.lost + self.corrupted + self.stalls + self.port_errors

    def open(self):
        self.ser = serial.Serial(self.port, self.baud, timeout=0, write_timeout=5)
        self.ser.reset_input_buffer()

    def close(self):
        if self.ser:
            self.ser.close()
            self.ser = None

    def _send(self, size):
        data = self.rng.randbytes(size)
        self.ser.write(data)
        self.sent += size
        return data

    def _receive(self, size, in_flight):
        """size байт или меньше, если линия замолчала раньше срока."""
        self.ser.timeout = in_flight * 10 / self.baud + self.margin
        data = self.ser.read(size)
        self.received += len(data)
        return data

    def probe(self):
        """Проходит ли через петлю хоть один кадр."""
        try:
            time.sleep(0.05)
            self.ser.reset_input_buffer()
            data = self._send(FRAME_SIZE)
            return self._receive(FRAME_SIZE, FRAME_SIZE) == data
        except PORT_ERRORS:
            return False

    def _check(self, want, got):
        if got == want:
            return True
        if len(got) < len(want):
            self.lost += 1
            log(f"ПОТЕРЯ: отправлено {len(want)} байт, вернулось {len(got)}")
        else:
            self.corrupted += 1
            bad = [i for i in range(len(want)) if want[i] != got[i]]
            log(f"ИСКАЖЕНИЕ: {len(bad)} из {len(want)} байт, первый — №{bad[0]}: "
                f"{want[bad[0]]:02x} -> {got[bad[0]]:02x}")
        return False

    def recover(self):
        """После ошибки: порт жив, оживает переоткрытием или мёртв."""
        if self.ser and self.probe():
            return
        self.stalls += 1
        log("ПОРТ ЗАМОЛЧАЛ, переоткрываю")
        for _ in range(MAX_DEAD_REOPENS):
            self.close()
            time.sleep(0.5)
            try:
                self.open()
            except PORT_ERRORS as exc:
                log(f"порт не открывается: {exc}")
                continue
            if self.probe():
                log("ожил после переоткрытия: вставал драйвер или USB")
                return
        self.dead = True
        log("не ожил и после переоткрытия: " +
            ("нет линии A/B, эха платы (перезагрузилась?) или адаптера" if self.rs485
             else "нет петли TX-RX или адаптера"))

    def frames(self, until, size=FRAME_SIZE):
        while time.monotonic() < until:
            start = time.monotonic()
            data = self._send(size)
            # по RS-485 кадр идёт туда и обратно по очереди, а не одновременно
            ok = self._check(data, self._receive(size, size * 2 if self.rs485 else size))
            took = time.monotonic() - start
            self.exchanges += 1
            if not ok:
                return False
            self.max_reply_ms = max(self.max_reply_ms, took * 1000)
            time.sleep(max(0.0, FRAME_PERIOD_S - took))
        return True

    def long_frames(self, until):
        return self.frames(until, LONG_FRAME_SIZE)

    def stream(self, until):
        in_flight = []
        while in_flight or time.monotonic() < until:
            while len(in_flight) < BLOCKS_IN_FLIGHT and time.monotonic() < until:
                in_flight.append(self._send(BLOCK_SIZE))
            if not in_flight:
                break
            got = self._receive(BLOCK_SIZE, BLOCK_SIZE * len(in_flight))
            self.exchanges += 1
            if got != in_flight[0]:
                # Потерянный байт сдвигает поток, и следующий блок добирает
                # длину: потерю видно, только если дочитать всё отправленное.
                want = b"".join(in_flight)
                if len(got) == BLOCK_SIZE and len(want) > len(got):
                    got += self._receive(len(want) - len(got), len(want))
                return self._check(want, got)
            in_flight.pop(0)
        return True

    def run(self, duration, phase=PHASE_S):
        end = time.monotonic() + duration
        loads = [("кадры", self.frames),
                 ("длинные кадры", self.long_frames) if self.rs485 else ("поток", self.stream)]
        n = 0
        while not self.dead and time.monotonic() < end:
            name, load = loads[n % len(loads)]
            n += 1
            until = min(end, time.monotonic() + phase)
            while not self.dead and time.monotonic() < until:
                try:
                    ok = load(until)
                except PORT_ERRORS as exc:
                    self.port_errors += 1
                    log(f"ОШИБКА ПОРТА: {exc}")
                    ok = False
                if not ok:
                    self.recover()
            log(f"{name}: обменов {self.exchanges}, принято {self.received / 1024:.0f} КБ, "
                f"ошибок {self.errors}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Стресс-тест USB-UART адаптера (петля TX-RX или эхо шлюза)")
    ap.add_argument("port", nargs="?", default="/dev/ttyUSB0")
    ap.add_argument("-b", "--baud", type=int, default=115200)
    ap.add_argument("-t", "--time", type=float, default=60, help="длительность, с")
    ap.add_argument("--rs485", metavar="АДРЕС_ПЛАТЫ",
                    help="линия A/B к шлюзу, эхо его uart2 (адрес[:порт WebSocket])")
    args = ap.parse_args(argv)

    users = port_users(args.port)
    if users:
        print(f"{args.port} занят процессом {', '.join(map(str, users))}: "
              "закройте его (эмулятор, minicom)", file=sys.stderr)
        return 2

    board = BoardEcho(args.rs485, args.baud) if args.rs485 else None
    started = time.time()
    test = EchoStress(args.port, args.baud, rs485=bool(board))
    try:
        if board:
            try:
                board.on()
            except Exception as exc:
                print(f"эхо на плате не включилось ({board.url}): {exc!r}", file=sys.stderr)
                return 2
        try:
            test.open()
        except PORT_ERRORS as exc:
            print(f"порт не открывается: {exc}", file=sys.stderr)
            return 2
        if not test.probe():
            print("эха нет: проверьте линию A-A, B-B до платы" if board
                  else "петля не отвечает: соедините TX и RX адаптера", file=sys.stderr)
            return 2

        log(f"{args.port}, {args.baud} бод, {args.time:.0f} с")
        try:
            test.run(args.time)
        except KeyboardInterrupt:
            log("прервано")
    finally:
        test.close()
        if board and board.saved:
            try:
                board.off()
            except Exception as exc:
                log(f"эхо uart2 на плате осталось включённым, перезагрузите её: {exc!r}")

    kernel = kernel_messages(started)
    print(f"\nобменов {test.exchanges}, отправлено {test.sent} байт, принято {test.received}")
    print(f"потерь {test.lost}, искажений {test.corrupted}, порт замолкал {test.stalls}, "
          f"ошибок порта {test.port_errors}")
    print(f"самый долгий ответ на кадр: {test.max_reply_ms:.1f} мс")
    print(f"сообщений ядра: {len(kernel)}")
    for line in kernel[:20]:
        print("  " + line)
    failed = bool(test.errors or kernel)
    print("ИТОГ: ЕСТЬ ОШИБКИ" if failed else "ИТОГ: БЕЗ ОШИБОК")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
