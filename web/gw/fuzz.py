"""Генераторы входов интерфейсов прибора для фаззинга страниц.

Приборов здесь нет: всё, что «прибор» отдаёт странице, — от генератора.
Порт с типом "fuzz" (DeviceSim(gw, uart2="fuzz", fuzz_seed=…)) берёт отсюда
ответы Modbus и приём; подписки, рассылки, очередь и AWT остаются за ядром
шлюза в DeviceSim. Всё от одного seed: упавший прогон повторяется тем же seed,
если входы запрашиваются в том же порядке (в тестах — да; в gw.serve порядок
зависит от того, что делает страница).

    fz = Fuzz(seed)
    await sim.uart_rx(2, *fz.uart_transfer())
    await gw.push_raw(fz.api_frame())
"""
import base64
import json
import random
import struct

from . import sim

BURST_MAX = 4096

ANSI = [b"\x1b[31m", b"\x1b[0m", b"\x1b[2J", b"\x1b[H", b"\x1b[?25l", b"\x1b]0;t\x07", b"\x1b["]
TEXT = ["ok", "ERROR", "привет", "Ж", "€", "😀", "\t", "\r\n", "\n", " ", "AT+GMR", "0x7F"]
UART_FIDS = [f"uart{n}.{a}" for n in (0, 1, 2) for a in ("rx", "config", "tx", "modbus")]


class Fuzz(random.Random):
    """random.Random с генераторами входов. Вид входа выбирается по весам:
    правдоподобное чаще, мусор реже — иначе страница почти не дойдёт до
    логики дальше первой проверки."""

    def pick(self, weighted):
        """[(вес, функция)] → результат случайно выбранной функции."""
        fns = [f for _, f in weighted]
        return self.choices(fns, weights=[w for w, _ in weighted])[0]()

    # ── приём UART ──────────────────────────────────────────────────────────

    def uart_data(self, max_len=BURST_MAX) -> bytes:
        return self.pick([
            (4, lambda: "".join(self.choices(TEXT, k=self.randint(1, 20))).encode()),
            (2, lambda: bytes(self.randint(0x20, 0x7E) for _ in range(self.randint(1, 200)))),
            (2, lambda: self.randbytes(self.randint(1, 300))),
            (1, lambda: b"".join(self.choices(ANSI + [b"x"], k=self.randint(1, 30)))),
            (1, lambda: bytes(self.randint(0, 0x1F) for _ in range(self.randint(1, 50)))),
            (1, lambda: self.randbytes(self.randint(max_len // 2, max_len))),
            (1, lambda: b""),
        ])

    def uart_transfer(self):
        """(данные, граница) для DeviceSim.uart_rx."""
        return self.uart_data(), self.choices(["#", "~", ""], weights=[6, 1, 2])[0]

    def split_utf8(self, text: str):
        """Текст, разрезанный на передачи посреди символов UTF-8: [(bytes, '')…, (bytes, '#')]."""
        data = text.encode()
        cuts = sorted(self.sample(range(1, len(data)), min(len(data) - 1, self.randint(1, 4)))) \
            if len(data) > 1 else []
        parts = [data[a:b] for a, b in zip([0] + cuts, cuts + [len(data)])]
        return [(x, "") for x in parts[:-1]] + [(parts[-1], "#")]

    def rx_text(self) -> str:
        """Строка RX для DeviceSim.uart_rx_raw — в том числе нарушающая формат."""
        b64 = lambda: base64.b64encode(self.uart_data(300)).decode()
        return self.pick([
            (4, lambda: "".join(b64() + self.choice("#~") for _ in range(self.randint(1, 5)))),
            (1, lambda: "".join(self.choices("#~", k=self.randint(1, 6)))),
            (1, lambda: ""),
            (1, lambda: b64()[: self.randint(1, 10)] + "#"),
            (1, lambda: "".join(self.choices("!@$%^&*()абв=", k=self.randint(1, 20)))),
            (1, lambda: "QQ==QQ==#"),
            (1, lambda: b64() * self.randint(10, 40)),
        ])

    # ── Modbus ──────────────────────────────────────────────────────────────

    def modbus_valid(self, request: bytes) -> bytes:
        """Правильный по форме ответ RTU на кадр запроса, значения случайные."""
        adr, fn = request[0], request[1]
        if fn in (1, 2, 3, 4):
            count = struct.unpack(">H", request[4:6])[0]
            size = 2 * count if fn in (3, 4) else (count + 7) // 8
            if size > 255:                        # не влезает в счётчик байт —
                return sim.with_crc(bytes([adr, fn | 0x80, 3]))   # Illegal Data Value
            return sim.with_crc(bytes([adr, fn, size]) + self.randbytes(size))
        return sim.with_crc(request[:6])          # 5, 6, 15, 16: эхо адреса и количества

    def modbus_response(self, request: bytes) -> bytes | None:
        """Ответ «прибора» на кадр запроса: правильный, искажённый, чужой,
        мусор или молчание."""
        adr, fn = request[0], request[1]
        good = self.modbus_valid(request)

        def flip():
            b = bytearray(good)
            b[self.randrange(len(b))] ^= 1 << self.randrange(8)
            return bytes(b)

        def recrc(body):
            return sim.with_crc(bytes(body))

        return self.pick([
            (4, lambda: good),
            (2, lambda: None),
            (1, flip),
            (1, lambda: good[: self.randint(0, len(good) - 1)]),
            (1, lambda: recrc([adr, fn | 0x80, self.randint(0, 255)])),
            (1, lambda: recrc([self.randint(0, 255), fn] + list(good[2:-2]))),
            (1, lambda: recrc([adr, self.randint(0, 255)] + list(self.randbytes(self.randint(0, 20))))),
            (1, lambda: recrc([adr, fn, self.randint(0, 255)] + list(self.randbytes(self.randint(0, 40))))),
            (1, lambda: self.randbytes(self.randint(0, 30))),
        ])

    # ── настройки и протокол ────────────────────────────────────────────────

    def uart_config(self) -> dict:
        value = lambda: self.pick([
            (3, lambda: self.choice([0, 1, 2, 7, 8, 9600, 115200])),
            (1, lambda: self.randint(-10, 1_000_000)),
            (1, lambda: self.choice(["", "x", None, [], {}, 1.5, True])),
        ])
        return {k: value() for k in self.sample(sim.UART_KEYS, self.randint(1, len(sim.UART_KEYS)))}

    def api_frame(self, fids=UART_FIDS) -> str:
        """Текст кадра прибора странице — от правдоподобного до битого JSON."""
        fid = self.choice(list(fids) + ["sys.info", "nope", ""])
        sid = self.choice([None, "0x00000001", "0xFFFFFFFF", 7, "zz", -1])
        arg = self.pick([
            (2, lambda: {"RX": self.rx_text()}),
            (1, lambda: self.uart_config()),
            (1, lambda: self.choice([None, 0, "", [], "строка", {"STA": "0x00000001"}])),
            (1, lambda: {"ADR": 1, "FN": 3, "CV": 0, "RA": 0, "RC": 2, "ERR": 0,
                         "RD": [self.randint(0, 65535) for _ in range(self.randint(0, 3))]}),
        ])
        frame = {"FID": fid, "ARG": arg}
        if sid is not None:
            frame["SID"] = sid
        if self.random() < 0.2:
            frame["STA"] = self.choice(["0x00000001", "0x00000002", "0x8000000E", "bad", 5])
        text = json.dumps(frame, ensure_ascii=False)
        return self.pick([
            (6, lambda: text),
            (1, lambda: text[: self.randint(0, len(text) - 1)]),
            (1, lambda: self.choice(["", "null", "[]", "42", '"x"', "{", "\x00"])),
        ])

