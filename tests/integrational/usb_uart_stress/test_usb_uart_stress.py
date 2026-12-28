"""Проверка самого стресс-теста без адаптера: петля — псевдотерминал, который
по заказу теряет, портит байты или замолкает до переоткрытия порта."""
import os
import pty
import select
import threading
import time
import tty

import pytest

import usb_uart_stress as stress


class FakeLoop:
    def __init__(self):
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        self.port = os.ttyname(self.slave)
        self.fault = None          # разовая порча куска: bytes -> bytes
        self.silent = False
        self.running = True
        self.thread = threading.Thread(target=self._echo, daemon=True)
        self.thread.start()

    def _echo(self):
        while self.running:
            if not select.select([self.master], [], [], 0.05)[0]:
                continue
            data = os.read(self.master, 4096)
            if self.fault:
                data, self.fault = self.fault(data), None
            if data and not self.silent:
                os.write(self.master, data)

    def close(self):
        self.running = False
        self.thread.join()
        os.close(self.master)
        os.close(self.slave)


@pytest.fixture
def loop():
    fake = FakeLoop()
    yield fake
    fake.close()


@pytest.fixture
def test_run(loop):
    t = stress.LoopbackStress(loop.port, 115200, margin=0.1)
    t.open()
    yield t
    t.close()


def counters(t):
    return (t.lost, t.corrupted, t.stalls, t.port_errors, t.dead)


def test_clean_loop_has_no_errors(test_run):
    test_run.run(0.6, phase=0.2)
    assert counters(test_run) == (0, 0, 0, 0, False)
    assert test_run.sent == test_run.received > stress.BLOCK_SIZE


@pytest.mark.parametrize("load", ["frames", "stream"])
@pytest.mark.parametrize("fault, expected", [
    (lambda d: d[:-1], (1, 0, 0, 0, False)),
    (lambda d: bytes([d[0] ^ 1]) + d[1:], (0, 1, 0, 0, False)),
])
def test_single_fault_is_counted_once(loop, test_run, load, fault, expected):
    loop.fault = fault
    until = time.monotonic() + 0.2
    assert getattr(test_run, load)(until) is False
    test_run.recover()
    assert counters(test_run) == expected
    assert getattr(test_run, load)(time.monotonic() + 0.1) is True


def test_stall_recovers_after_reopen(loop, test_run, monkeypatch):
    loop.silent = True
    real_open = test_run.open

    def reopen():
        loop.silent = False
        real_open()
    monkeypatch.setattr(test_run, "open", reopen)
    test_run.run(1.5)
    assert counters(test_run) == (1, 0, 1, 0, False)


def test_dead_loop_stops_the_run(loop, test_run):
    loop.silent = True
    start = time.monotonic()
    test_run.run(60)
    assert counters(test_run) == (1, 0, 1, 0, True)
    assert time.monotonic() - start < 10


def test_main_refuses_busy_port(monkeypatch, capsys):
    monkeypatch.setattr(stress, "port_users", lambda port: [123])
    assert stress.main(["/dev/null"]) == 2
    assert "123" in capsys.readouterr().err


@pytest.mark.parametrize("kernel, code", [([], 0), (["ttyUSB0: urb stopped: -32"], 1)])
def test_main_exit_code(loop, monkeypatch, kernel, code):
    monkeypatch.setattr(stress, "kernel_messages", lambda since: kernel)
    assert stress.main([loop.port, "-t", "0.3"]) == code


def test_main_without_loop(loop):
    loop.silent = True
    assert stress.main([loop.port, "-t", "1"]) == 2


def test_kernel_filter():
    assert stress.KERNEL_RE.search("usb 1-2: clear tt 1 (9082) error -71")
    assert stress.KERNEL_RE.search("ch341-uart ttyUSB0: urb stopped: -32")
    assert not stress.KERNEL_RE.search("wlp2s0: associated")
