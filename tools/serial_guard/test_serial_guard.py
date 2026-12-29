"""Прослойка без адаптера: настоящий порт изображает псевдотерминал, журнал
ядра — обычный канал."""
import os
import pty
import threading
import time
import tty

import pytest
import serial

import serial_guard as sg


class PipeKernel(sg.KernelLog):
    def __init__(self, name):
        self.name, self.tail, self.proc = name, b"", None
        self.fd, self.out = os.pipe()

    def say(self, text):
        os.write(self.out, text.encode())


class Rig:
    def __init__(self, tmp_path, silence):
        self.dev_master, self.dev_slave = pty.openpty()
        tty.setraw(self.dev_slave)
        self.port = str(tmp_path / "ttyUSB7")
        os.symlink(os.ttyname(self.dev_slave), self.port)
        self.kernel = PipeKernel("ttyUSB7")
        self.link = str(tmp_path / "guard")
        self.guard = sg.SerialGuard(self.port, self.link, 115200, silence, self.kernel)
        self.thread = threading.Thread(target=self.guard.run, daemon=True)
        self.thread.start()
        assert wait(lambda: self.guard.ser)
        self.client = serial.Serial(self.link, 115200, timeout=1)

    def line_to_client(self, data):
        os.write(self.dev_master, data)
        return self.client.read(len(data))

    def client_to_line(self, data):
        self.client.write(data)
        return os.read(self.dev_master, 100)

    def close(self):
        self.guard.running = False
        self.thread.join()
        self.client.close()
        self.guard.close()


def wait(cond, limit=3):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def make(tmp_path):
    rigs = []

    def _make(silence=0):
        rigs.append(Rig(tmp_path, silence))
        return rigs[-1]
    yield _make
    for r in rigs:
        r.close()


ALL_BYTES = bytes(range(256))


def test_passes_every_byte_both_ways(make):
    rig = make()
    assert rig.line_to_client(ALL_BYTES) == ALL_BYTES
    assert rig.client_to_line(ALL_BYTES[:100]) == ALL_BYTES[:100]
    assert rig.guard.reopens == 0


def test_kernel_stop_reopens_and_client_keeps_working(make):
    rig = make()
    # строка приходит из канала двумя кусками
    rig.kernel.say("ch341-uart ttyUSB7: usb_serial_generic_read_bulk_callback - urb st")
    time.sleep(0.05)
    assert rig.guard.reopens == 0
    rig.kernel.say("opped: -32\n")
    assert wait(lambda: rig.guard.reopens == 1 and rig.guard.ser)
    assert rig.line_to_client(b"after") == b"after"
    assert rig.client_to_line(b"reply") == b"reply"


@pytest.mark.parametrize("line", [
    "ch341-uart ttyUSB70: usb_serial_generic_read_bulk_callback - urb stopped: -32\n",
    "ch341-uart ttyUSB7: usb_serial_generic_write_bulk_callback - nonzero urb status: -71\n",
    "usb 1-2: clear tt 1 (9082) error -71\n",
])
def test_other_kernel_lines_do_not_reopen(make, line):
    rig = make()
    rig.kernel.say(line)
    assert rig.line_to_client(b"x") == b"x"
    time.sleep(0.1)
    assert rig.guard.reopens == 0


def test_kernel_log_end_does_not_stop_guard(make):
    rig = make()
    os.close(rig.kernel.out)
    assert wait(lambda: rig.kernel.fd is None)
    assert rig.line_to_client(b"x") == b"x"


def test_silence_reopens_and_data_stops_it(make, capsys):
    rig = make(silence=0.2)
    assert wait(lambda: rig.guard.reopens >= 2)
    assert rig.line_to_client(b"alive") == b"alive"
    assert wait(lambda: not rig.guard.quiet)
    assert capsys.readouterr().out.count("тишина") == 1


def test_steady_traffic_is_not_silence(make):
    rig = make(silence=0.3)
    for _ in range(10):
        assert rig.line_to_client(b"x") == b"x"
        time.sleep(0.08)
    assert rig.guard.reopens == 0


def test_unplugged_adapter_is_awaited(make):
    rig = make()
    os.unlink(rig.port)
    os.close(rig.dev_slave)
    os.close(rig.dev_master)
    assert wait(lambda: rig.guard.reopens >= 1 and rig.guard.ser is None)
    rig.client.write(b"lost")              # адаптера нет: байты теряются, не копятся

    rig.dev_master, rig.dev_slave = pty.openpty()
    tty.setraw(rig.dev_slave)
    time.sleep(0.2)
    os.symlink(os.ttyname(rig.dev_slave), rig.port)
    assert wait(lambda: rig.guard.ser)
    assert rig.line_to_client(b"back") == b"back"
    assert rig.client_to_line(b"new") == b"new"


def test_link_is_removed_on_close(tmp_path):
    rig = Rig(tmp_path, 0)
    rig.close()
    assert not os.path.lexists(rig.link)


def test_main_keeps_foreign_file(tmp_path):
    f = tmp_path / "file"
    f.write_text("data")
    assert sg.main(["/dev/null", "--link", str(f)]) == 2
    assert f.read_text() == "data"
