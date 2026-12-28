#!/usr/bin/env python3
"""Стресс-тест USB-UART адаптера в петле: TX соединён с RX, больше ничего.

    python3 usb_uart_stress.py /dev/ttyUSB0            # минута
    python3 usb_uart_stress.py /dev/ttyUSB0 -t 1800    # полчаса

Две нагрузки по очереди, по 10 с:
  кадры  — 8 байт раз в 11 мс, как опрос Modbus;
  поток  — блоки по 1 КБ без пауз, линия занята в обе стороны.

Отправленное сверяется с принятым побайтно. Если порт замолчал, тест
переоткрывает его: ожил — встал драйвер или USB, не ожил — нет петли или
адаптера. Сообщения ядра об адаптере печатаются в конце.

Код возврата: 0 — без ошибок, 1 — были ошибки, 2 — тест не начался.
"""
import argparse
import glob
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime

import serial

FRAME_SIZE, FRAME_PERIOD_S = 8, 0.011
BLOCK_SIZE = 1024
BLOCKS_IN_FLIGHT = 2      # вместе меньше приёмного буфера tty (4 КБ)
PHASE_S = 10
REPLY_MARGIN_S = 0.5
MAX_DEAD_REOPENS = 3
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


class LoopbackStress:
    def __init__(self, port, baud, margin=REPLY_MARGIN_S):
        self.port, self.baud, self.margin = port, baud, margin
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
        except (serial.SerialException, OSError):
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
            except (serial.SerialException, OSError) as exc:
                log(f"порт не открывается: {exc}")
                continue
            if self.probe():
                log("ожил после переоткрытия: вставал драйвер или USB")
                return
        self.dead = True
        log("не ожил и после переоткрытия: нет петли TX-RX или адаптера")

    def frames(self, until):
        while time.monotonic() < until:
            start = time.monotonic()
            data = self._send(FRAME_SIZE)
            ok = self._check(data, self._receive(FRAME_SIZE, FRAME_SIZE))
            took = time.monotonic() - start
            self.exchanges += 1
            if not ok:
                return False
            self.max_reply_ms = max(self.max_reply_ms, took * 1000)
            time.sleep(max(0.0, FRAME_PERIOD_S - took))
        return True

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
        loads = [("кадры", self.frames), ("поток", self.stream)]
        n = 0
        while not self.dead and time.monotonic() < end:
            name, load = loads[n % len(loads)]
            n += 1
            until = min(end, time.monotonic() + phase)
            while not self.dead and time.monotonic() < until:
                try:
                    ok = load(until)
                except (serial.SerialException, OSError) as exc:
                    self.port_errors += 1
                    log(f"ОШИБКА ПОРТА: {exc}")
                    ok = False
                if not ok:
                    self.recover()
            log(f"{name}: обменов {self.exchanges}, принято {self.received / 1024:.0f} КБ, "
                f"ошибок {self.errors}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Стресс-тест USB-UART адаптера (TX соединён с RX)")
    ap.add_argument("port", nargs="?", default="/dev/ttyUSB0")
    ap.add_argument("-b", "--baud", type=int, default=115200)
    ap.add_argument("-t", "--time", type=float, default=60, help="длительность, с")
    args = ap.parse_args(argv)

    users = port_users(args.port)
    if users:
        print(f"{args.port} занят процессом {', '.join(map(str, users))}: "
              "закройте его (эмулятор, minicom)", file=sys.stderr)
        return 2

    started = time.time()
    test = LoopbackStress(args.port, args.baud)
    try:
        test.open()
    except (serial.SerialException, OSError) as exc:
        print(f"порт не открывается: {exc}", file=sys.stderr)
        return 2
    if not test.probe():
        test.close()
        print("петля не отвечает: соедините TX и RX адаптера", file=sys.stderr)
        return 2

    log(f"{args.port}, {args.baud} бод, {args.time:.0f} с")
    try:
        test.run(args.time)
    except KeyboardInterrupt:
        log("прервано")
    finally:
        test.close()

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
