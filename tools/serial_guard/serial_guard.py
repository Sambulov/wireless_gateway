#!/usr/bin/env python3
"""Прослойка над USB-UART адаптером: сама переоткрывает порт, когда он встал.

    python3 serial_guard.py /dev/ttyUSB0 -b 115200
    python3 innovert_virtual.py --port /tmp/ttyGUARD --baud 115200

После ошибки USB драйвер Linux прекращает приём до следующего открытия порта, а
программе об этом не сообщает: для неё это просто тишина. Прослойка держит
настоящий порт, отдаёт программам виртуальный (ссылка /tmp/ttyGUARD) и
переоткрывает настоящий, когда:
  - ядро пишет «ttyUSBx: ... urb stopped» (нужен доступ к journalctl -k);
  - порт вернул ошибку или адаптер отключили — ждёт, пока появится снова;
  - из линии ничего не приходит дольше --silence секунд.

Байты, попавшие на сбой, теряются: повторить запрос должен протокол. Скорость
задаётся здесь, скорость виртуального порта ни на что не влияет.
"""
import argparse
import os
import pty
import select
import signal
import subprocess
import sys
import termios
import time
import tty
from datetime import datetime

import serial

RETRY_S = 0.3
PORT_ERRORS = (serial.SerialException, OSError, termios.error)


def log(text):
    print(f"[{datetime.now():%H:%M:%S.%f}"[:-3] + f"] {text}", flush=True)


class KernelLog:
    """Новые строки журнала ядра о том, что приём на порту остановлен."""

    def __init__(self, port):
        self.name = os.path.basename(os.path.realpath(port))
        self.tail = b""
        try:
            self.proc = subprocess.Popen(["journalctl", "-kf", "-n0", "-o", "cat"],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.fd = self.proc.stdout.fileno()
        except OSError:
            self.proc = self.fd = None

    def stopped(self):
        """Прочитать готовое. True — приём встал, None — журнал закрылся."""
        data = os.read(self.fd, 65536)
        if not data:
            self.fd = None
            return None
        *lines, self.tail = (self.tail + data).split(b"\n")
        return any(f"{self.name}:".encode() in line and b"urb stopped" in line for line in lines)

    def close(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait()


class SerialGuard:
    def __init__(self, port, link, baud, silence, kernel=None, **frame):
        self.port, self.link, self.baud, self.silence = port, link, baud, silence
        self.kernel, self.frame = kernel, frame
        self.ser = None
        self.reopens = 0
        self.quiet = False         # о тишине уже сообщено
        self.last_rx = time.monotonic()
        self.next_try = 0.0
        self.running = True
        # Свой конец клиента держим открытым: иначе, пока клиента нет, чтение
        # виртуального порта возвращало бы ошибку.
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        os.set_blocking(self.master, False)
        if os.path.islink(link):
            os.unlink(link)
        os.symlink(os.ttyname(self.slave), link)

    def close(self):
        self._close_port()
        if os.path.islink(self.link) and os.readlink(self.link) == os.ttyname(self.slave):
            os.unlink(self.link)
        os.close(self.master)
        os.close(self.slave)

    def _close_port(self):
        if self.ser:
            try:
                self.ser.close()
            except PORT_ERRORS:
                pass
            self.ser = None

    def _open_port(self):
        self.next_try = time.monotonic() + RETRY_S
        try:
            self.ser = serial.Serial(self.port, self.baud, timeout=0, write_timeout=1, **self.frame)
        except PORT_ERRORS:
            return
        self.last_rx = time.monotonic()
        if not self.quiet:
            log(f"{self.port} открыт")

    def _reopen(self, reason):
        if not self.quiet:
            log(f"{reason}, переоткрываю")
        self.reopens += 1
        self._close_port()
        self._open_port()

    def _from_line(self):
        data = os.read(self.ser.fileno(), 4096)
        if not data:
            raise OSError("адаптер отключён")
        self.last_rx = time.monotonic()
        if self.quiet:
            self.quiet = False
            log("данные снова идут")
        try:
            os.write(self.master, data)
        except BlockingIOError:
            pass                   # клиент не читает: копить старое незачем

    def _from_client(self):
        data = os.read(self.master, 4096)
        if self.ser:
            self.ser.write(data)

    def step(self, wait=0.1):
        if not self.ser and time.monotonic() >= self.next_try:
            self._open_port()
        fds = [self.master]
        if self.ser:
            fds.append(self.ser.fileno())
        if self.kernel and self.kernel.fd is not None:
            fds.append(self.kernel.fd)
        ready = select.select(fds, [], [], wait)[0]
        try:
            if self.ser and self.ser.fileno() in ready:
                self._from_line()
            if self.master in ready:
                self._from_client()
        except PORT_ERRORS as exc:
            self.quiet = False
            self._reopen(f"ошибка порта ({exc})")
            return
        if self.kernel and self.kernel.fd in ready:
            stopped = self.kernel.stopped()
            if stopped is None:
                log("журнал ядра недоступен, слежу только за тишиной")
            elif stopped:
                self.quiet = False
                self._reopen("ядро остановило приём")
                return
        if self.ser and self.silence and time.monotonic() - self.last_rx > self.silence:
            self._reopen(f"тишина дольше {self.silence:g} с")
            self.quiet = True      # дальше переоткрываем молча, пока нет данных

    def run(self):
        while self.running:
            self.step()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Прослойка, переоткрывающая вставший USB-UART порт")
    ap.add_argument("port", nargs="?", default="/dev/ttyUSB0")
    ap.add_argument("-b", "--baud", type=int, default=115200)
    ap.add_argument("--parity", default="N", choices=["N", "E", "O"])
    ap.add_argument("--stopbits", type=int, default=1, choices=[1, 2])
    ap.add_argument("--link", default="/tmp/ttyGUARD", help="виртуальный порт для программ")
    ap.add_argument("--silence", type=float, default=3,
                    help="переоткрыть после стольких секунд тишины, 0 — не следить")
    args = ap.parse_args(argv)

    if os.path.lexists(args.link) and not os.path.islink(args.link):
        print(f"{args.link} уже есть и это не ссылка", file=sys.stderr)
        return 2
    kernel = KernelLog(args.port)
    guard = SerialGuard(args.port, args.link, args.baud, args.silence, kernel,
                        parity=args.parity, stopbits=args.stopbits)

    def stop(*_):
        guard.running = False
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    log(f"{args.port} -> {args.link}, {args.baud} бод")
    try:
        guard.run()
    finally:
        guard.close()
        kernel.close()
        log(f"остановлена, переоткрытий: {guard.reopens}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
