"""Проверка самого стресс-теста без адаптера: петля — псевдотерминал, который
по заказу теряет, портит байты или замолкает до переоткрытия порта."""
import asyncio
import json
import os
import pty
import select
import termios
import threading
import time
import tty

import pytest
from aiohttp import web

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
    t = stress.EchoStress(loop.port, 115200, margin=0.1)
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


def test_unplugged_adapter_is_reported(loop, monkeypatch, capsys):
    # регрессия: termios.error от пропавшего адаптера ронял тест без итога
    monkeypatch.setattr(stress, "kernel_messages", lambda since: [])
    real_send = stress.EchoStress._send
    sent = []

    def unplugged(*args):
        raise termios.error(5, "Input/output error")

    def send(self, size):
        sent.append(size)
        if len(sent) == 5:
            monkeypatch.setattr(stress.serial.Serial, "reset_input_buffer", unplugged)
            raise stress.serial.SerialException("device disconnected")
        return real_send(self, size)
    monkeypatch.setattr(stress.EchoStress, "_send", send)
    assert stress.main([loop.port, "-t", "30"]) == 1
    out = capsys.readouterr().out
    assert "порт замолкал 1, ошибок порта 1" in out
    assert "ИТОГ: ЕСТЬ ОШИБКИ" in out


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


# ── RS-485: эхо через плату ──────────────────────────────────────────────────

CONFIG = {"BR": 9600, "WL": 1, "PAR": 2, "SB": 1, "MODE": 0, "IDLE_CH": 4}


class FakeBoard:
    """uart2.config и uart2.echo шлюза; смену настроек ещё и рассылает без SID."""

    def __init__(self):
        self.config, self.echo, self.calls = dict(CONFIG), 0, []
        self.accept_echo = True
        self.aio = asyncio.new_event_loop()
        self.runner = None
        ready = threading.Event()
        self.thread = threading.Thread(target=self._serve, args=(ready,), daemon=True)
        self.thread.start()
        assert ready.wait(5)

    def _serve(self, ready):
        asyncio.set_event_loop(self.aio)
        self.aio.run_until_complete(self._start())
        ready.set()
        self.aio.run_forever()

    async def _start(self):
        app = web.Application()
        app.router.add_get("/api", self._api)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.host = "127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]

    async def _api(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            req = json.loads(msg.data)
            fid, arg = req["FID"], req["ARG"]
            self.calls.append((fid, arg))
            if fid == "uart2.echo":
                self.echo = arg["E"] if self.accept_echo else 0
                reply = {"E": self.echo}
            else:
                self.config.update({k: v for k, v in arg.items() if k != "WL"})
                reply = self.config
                await ws.send_str(json.dumps({"FID": fid, "ARG": reply}))
            await ws.send_str(json.dumps({"FID": fid, "SID": "0x%08x" % req["SID"], "ARG": reply}))
        return ws

    def close(self):
        asyncio.run_coroutine_threadsafe(self.runner.cleanup(), self.aio).result(5)
        self.aio.call_soon_threadsafe(self.aio.stop)
        self.thread.join()


@pytest.fixture
def board():
    fake = FakeBoard()
    yield fake
    fake.close()


def test_rs485_run_sets_echo_and_restores_port(loop, board, monkeypatch):
    monkeypatch.setattr(stress, "kernel_messages", lambda since: [])
    assert stress.main([loop.port, "-t", "0.3", "--rs485", board.host]) == 0
    assert board.calls == [
        ("uart2.config", {}),
        ("uart2.config", {"BR": 115200, "WL": 8, "PAR": 0, "SB": 1, "MODE": 1}),
        ("uart2.echo", {"E": 1}),
        ("uart2.echo", {"E": 0}),
        ("uart2.config", {"BR": 9600, "WL": 1, "PAR": 2, "SB": 1, "MODE": 0}),
    ]


def test_rs485_never_sends_more_than_echo_can_hold(loop):
    t = stress.EchoStress(loop.port, 115200, margin=0.1, rs485=True)
    t.open()
    sizes = set()
    send = t._send
    t._send = lambda size: sizes.add(size) or send(size)
    t.run(0.4, phase=0.1)
    t.close()
    assert counters(t) == (0, 0, 0, 0, False)
    assert sizes == {8, 100}


def test_rs485_no_line_restores_port(loop, board):
    loop.silent = True
    assert stress.main([loop.port, "-t", "1", "--rs485", board.host]) == 2
    assert (board.echo, board.config) == (0, CONFIG)


def test_rs485_echo_refused_restores_port(loop, board):
    board.accept_echo = False
    assert stress.main([loop.port, "-t", "1", "--rs485", board.host]) == 2
    assert board.config == CONFIG


def test_rs485_board_unreachable(loop):
    assert stress.main([loop.port, "-t", "1", "--rs485", "127.0.0.1:1"]) == 2
