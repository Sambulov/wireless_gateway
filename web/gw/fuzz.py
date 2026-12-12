"""Фаззинг страниц: TestGateway отвечает на любой запрос данными генератора.

Прибора нет, и шлюз ничего не моделирует — ни прибор, ни подписки. Генератор
знает только форму ответов API (какие поля в ARG у uartN.modbus, sys.files…),
чтобы страница доходила до своей логики дальше первой проверки. Значения,
типы, задержки и сами кадры случайные, в том числе неправильные: долю ответов
не по форме (молчание, случайный статус, случайный JSON, битый кадр) задаёт
noise.

Кроме ответов шлюз сам шлёт кадры без SID по тем FID, которые страница уже
вызывала, — feed() или раз в interval секунд.

    fz = FuzzGateway(gw, seed=3).install()
    await fz.feed()                          # кадр от генератора по каждому FID страницы
    await fz.rx("uart2.rx", b"text", "#")    # свои байты кадрами приёма
    await gw.push_raw(fz.fuzz("x").api_frame())

У каждого FID свой генератор (seed:FID): порядок запросов разных FID на данные
не влияет, тот же seed повторяет упавший прогон.
"""
import asyncio
import base64
import json
import random
import re

from . import protocol

BURST_MAX = 4096
UART_RX_FRAME_DATA_MAX = 2048       # данных в одном кадре uartN.rx у прошивки
UART_KEYS = ("BR", "WL", "PAR", "SB", "MODE", "IDLE_CH")
UART_FID = re.compile(r"uart\d+\.(\w+)$")

ANSI = [b"\x1b[31m", b"\x1b[0m", b"\x1b[2J", b"\x1b[H", b"\x1b[?25l", b"\x1b]0;t\x07", b"\x1b["]
TEXT = ["ok", "ERROR", "привет", "Ж", "€", "😀", "\t", "\r\n", "\n", " ", "AT+GMR", "0x7F"]
KEYS = ["RX", "BR", "ERR", "RD", "STA", "FILES", "written", "ARG", "", "ключ"]
STATUSES = [protocol.STA_COMPLETE, protocol.STA_EXECUTING, protocol.STA_CANCELED,
            protocol.STA_BUSY, protocol.STA_BAD_REQ, protocol.STA_NO_FID, protocol.STA_BAD_ARG,
            protocol.STA_TIMEOUT, protocol.STA_NO_HANDLER]


def rx_frames(data: bytes, boundary="#"):
    """Байты одной передачи → строки RX, как их режет прошивка: больше 2048
    байт — несколько кадров, разделитель только у последнего. boundary: '#' —
    передача кончилась, '~' — потеря, '' — ещё идёт."""
    if boundary not in ("#", "~", ""):
        raise ValueError(boundary)
    pieces = [data[i:i + UART_RX_FRAME_DATA_MAX]
              for i in range(0, len(data), UART_RX_FRAME_DATA_MAX)] or [b""]
    out = [base64.b64encode(x).decode() for x in pieces]
    out[-1] += boundary
    return [x for x in out if x]


class Fuzz(random.Random):
    """random.Random с генераторами данных. Вид выбирается по весам:
    правдоподобное чаще, мусор реже."""

    def pick(self, weighted):
        """[(вес, функция)] → результат случайно выбранной функции."""
        fns = [f for _, f in weighted]
        return self.choices(fns, weights=[w for w, _ in weighted])[0]()

    # ── любые значения ──────────────────────────────────────────────────────

    def json_value(self, depth=2):
        leaf = [
            (1, lambda: None),
            (1, lambda: self.choice([True, False])),
            (2, lambda: self.choice([0, 1, -1, 255, 65535, 2**31, -2**31, 2**53 + 1])),
            (1, lambda: self.uniform(-1e6, 1e6)),
            (2, lambda: "".join(self.choices(TEXT, k=self.randint(0, 5)))),
        ]
        nested = [
            (1, lambda: [self.json_value(depth - 1) for _ in range(self.randint(0, 4))]),
            (2, lambda: {self.choice(KEYS): self.json_value(depth - 1)
                         for _ in range(self.randint(0, 4))}),
        ]
        return self.pick(leaf + (nested if depth > 0 else []))

    def mutate(self, arg: dict) -> dict:
        """Чаще как есть; иногда без поля, с полем не того типа или с лишним."""
        arg = dict(arg)

        def drop():
            if arg:
                del arg[self.choice(list(arg))]

        def retype():
            if arg:
                arg[self.choice(list(arg))] = self.json_value(1)

        def extra():
            arg[self.choice(KEYS)] = self.json_value(1)

        self.pick([(8, lambda: None), (1, drop), (1, retype), (1, extra)])
        return arg

    def status(self):
        return self.pick([(6, lambda: self.choice(STATUSES)), (1, lambda: self.getrandbits(32))])

    def delay(self, delay_max):
        return self.pick([(8, lambda: 0), (2, lambda: self.uniform(0, 0.05)),
                          (1, lambda: self.uniform(0, delay_max))])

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

    def split_utf8(self, text: str):
        """Текст, разрезанный на передачи посреди символов UTF-8: [(bytes, '')…, (bytes, '#')]."""
        data = text.encode()
        cuts = sorted(self.sample(range(1, len(data)), min(len(data) - 1, self.randint(1, 4)))) \
            if len(data) > 1 else []
        parts = [data[a:b] for a, b in zip([0] + cuts, cuts + [len(data)])]
        return [(x, "") for x in parts[:-1]] + [(parts[-1], "#")]

    def rx_text(self) -> str:
        """Строка RX — чаще в формате прошивки, иногда нарушающая его."""
        b64 = lambda n: base64.b64encode(self.uart_data(n)).decode()
        return self.pick([
            (4, lambda: (rx_frames(self.uart_data(UART_RX_FRAME_DATA_MAX),
                                   self.choices(["#", "~", ""], weights=[6, 1, 2])[0]) or [""])[0]),
            (2, lambda: "".join(b64(300) + self.choice("#~") for _ in range(self.randint(1, 5)))),
            (1, lambda: "".join(self.choices("#~", k=self.randint(1, 6)))),
            (1, lambda: ""),
            (1, lambda: b64(300)[: self.randint(1, 10)] + "#"),
            (1, lambda: "".join(self.choices("!@$%^&*()абв=", k=self.randint(1, 20)))),
            (1, lambda: "QQ==QQ==#"),
        ])

    # ── ответы по форме API ─────────────────────────────────────────────────

    def config_arg(self, request=None) -> dict:
        """Настройки порта; на применение — чаще то, что просили."""
        cfg = {
            "BR": self.choice([1200, 9600, 19200, 57600, 115200, 500000]),
            "WL": self.choice([0, 1]),
            "PAR": self.choice([0, 1, 2]),
            "SB": self.choice([1, 2, 3]),
            "MODE": self.choice([0, 1, 2]),
            "IDLE_CH": self.randint(1, 255),
        }
        if isinstance(request, dict) and self.random() < 0.75:
            cfg.update({k: v for k, v in request.items() if k in UART_KEYS})
        return self.mutate(cfg)

    def tx_arg(self, request) -> dict:
        n = len(request) * 3 // 4 if isinstance(request, str) else 0
        written = self.pick([(6, lambda: n), (1, lambda: 0), (1, lambda: self.randint(0, n)),
                             (1, lambda: n + self.randint(1, 10))])
        return self.mutate({"written": written, "left": max(0, n - written), "offer": n})

    def word(self):
        return self.pick([(8, lambda: self.randint(0, 65535)),
                          (1, lambda: self.choice([0, 32767, 32768, 65535])),
                          (1, lambda: self.randint(-70000, 70000))])

    def modbus_arg(self, request) -> dict:
        """Ответ на uartN.modbus: адрес и функция — из запроса, данные случайные."""
        req = request if isinstance(request, dict) else {}

        def num(key, default):
            v = req.get(key)
            return v if isinstance(v, int) and not isinstance(v, bool) else default

        out = {"ADR": num("ADR", self.randint(0, 255)), "FN": num("FN", 3), "CV": 0,
               "RA": num("RA", 0), "RC": 0, "ERR": 0, "RD": []}
        err = self.pick([(6, lambda: 0), (2, lambda: 1), (1, lambda: self.choice([2, 3, 5])),
                         (1, lambda: self.randint(0, 255))])
        if err:
            out.update(ERR=err, CV=self.choice([1, 2, 3, 4, 0x0B, self.randint(0, 255)]))
            return self.mutate(out)
        rvc = max(0, min(num("RVC", 1), 125))
        n = self.pick([(6, lambda: rvc), (1, lambda: 0), (1, lambda: self.randint(0, 130))])
        out["RD"] = [self.word() for _ in range(n)]
        out["RC"] = n
        return self.mutate(out)

    def files_arg(self, request) -> dict:
        path = request.get("PATH") if isinstance(request, dict) else None
        path = path if isinstance(path, str) and path else "/"
        name = lambda: self.pick([
            (3, lambda: self.choice(["innovert.jsonc", "s111.jsonc", "regmaps", "index.html"])),
            (1, lambda: "".join(self.choices(TEXT, k=self.randint(0, 4))) + ".jsonc"),
            (1, lambda: self.choice(["", "..", "a/b", "очень длинное имя " * 10])),
        ])
        files = [{"NAME": name(), "SIZE": self.choice([0, 1, 4096, -1, 2**32]),
                  "DIR": self.random() < 0.3} for _ in range(self.randint(0, 8))]
        out = {"STA": "0x00000000", "TOTAL": 2_162_688, "USED": self.randint(0, 2_162_688),
               "PATH": path, "FILES": files}
        if path != "/":
            out["PARENT"] = path.rsplit("/", 1)[0] or "/"
        if self.random() < 0.1:
            out.update(STA="0x80000003", ERR=self.choice(["PATH", "FS"]))
        return self.mutate(out)

    def info_arg(self) -> dict:
        return self.mutate({"STA": "0x00000000", "UPTIME": self.randint(0, 2**32),
                            "HEAP": self.randint(0, 300_000)})

    def api_frame(self, fids=("uart2.rx",), sid=None) -> str:
        """Текст кадра странице — от правдоподобного до битого JSON."""
        fid = self.choice(list(fids) + ["sys.info", "nope", ""])
        sid = self.choice([sid, None, "0x00000001", "0xFFFFFFFF", 7, "zz", -1])
        arg = self.pick([
            (2, lambda: {"RX": self.rx_text()}),
            (1, lambda: self.config_arg()),
            (1, lambda: self.json_value()),
            (1, lambda: self.modbus_arg({})),
        ])
        frame = {"FID": fid, "ARG": arg}
        if sid is not None:
            frame["SID"] = protocol.sid_text(sid) if isinstance(sid, int) and sid >= 0 else sid
        if self.random() < 0.2:
            frame["STA"] = self.choice(["0x00000001", "0x00000002", "0x8000000E", "bad", 5])
        text = json.dumps(frame, ensure_ascii=False)
        return self.pick([
            (6, lambda: text),
            (1, lambda: text[: self.randint(0, len(text) - 1)]),
            (1, lambda: self.choice(["", "null", "[]", "42", '"x"', "{", "\x00"])),
        ])


class FuzzGateway:
    """Маршрут TestGateway на все FID: ответы и кадры от генератора."""

    def __init__(self, gw, seed=0, noise=0.2, interval=None, delay_max=0.5, feeds=None):
        self.gw, self.seed = gw, seed
        self.noise = noise              # доля ответов не по форме API
        self.interval = interval        # секунд между кадрами feed(); None — только по вызову
        self.feeds = feeds              # fid → bool: каким FID страницы feed() шлёт кадры; None — всем
        self.delay_max = delay_max
        self._fuzz = {}

    def fuzz(self, fid) -> Fuzz:
        if fid not in self._fuzz:
            self._fuzz[fid] = Fuzz(f"{self.seed}:{fid}")
        return self._fuzz[fid]

    def install(self):
        self.gw.route(lambda fid: True, self.handle)
        if self.interval:
            self.gw.spawn(self._feed_loop())
        return self

    async def _feed_loop(self):
        while True:
            await asyncio.sleep(self.interval)
            await self.feed()

    def page_fids(self):
        """FID, которые страница вызывала (на живых соединениях)."""
        return sorted({f for c in self.gw.connections for f in c.sids})

    async def feed(self, fid=None):
        """Кадр без SID от генератора: по fid или по каждому FID страницы из feeds."""
        fids = [fid] if fid else [f for f in self.page_fids() if self.feeds is None or self.feeds(f)]
        for f in fids:
            await self.gw.push(f, self._feed_arg(f))

    async def rx(self, fid, data: bytes, boundary="#"):
        for text in rx_frames(data, boundary):
            await self.gw.push(fid, {"RX": text})

    def _feed_arg(self, fid):
        fz = self.fuzz(fid)
        m = UART_FID.match(fid)
        kind = m.group(1) if m else None
        if kind == "rx":
            return {"RX": fz.rx_text()}
        if kind == "config":
            return fz.config_arg()
        if kind == "modbus":
            return fz.modbus_arg({})
        return fz.json_value()

    async def handle(self, gw, r):
        fz = self.fuzz(r.fid)
        await asyncio.sleep(fz.delay(self.delay_max))
        if fz.random() < self.noise:
            return await fz.pick([
                (2, lambda: asyncio.sleep(0)),
                (2, lambda: r.status(fz.status())),
                (2, lambda: r.respond(fz.json_value())),
                (1, lambda: gw.push_raw(fz.api_frame([r.fid], sid=r.sid), conn=r.conn)),
            ])
        await self._reply(r, fz)

    async def _reply(self, r, fz):
        m = UART_FID.match(r.fid)
        kind = m.group(1) if m else r.fid
        if kind == "rx":
            return await r.status(protocol.STA_EXECUTING)      # «принято, данные пойдут»
        if kind == "config":
            return await r.respond(fz.config_arg(r.arg))
        if kind == "tx":
            await r.respond(fz.tx_arg(r.arg))
            if fz.random() < 0.5:
                await self.feed(r.fid[:-len("tx")] + "rx")
            return
        if kind == "modbus":
            return await r.respond(fz.modbus_arg(r.arg))
        if m and kind == "echo":
            return await r.respond(fz.mutate({"E": fz.choice([0, 1])}))
        if kind == "echo":
            return await r.respond(r.arg)
        if kind == "sys.info":
            return await r.respond(fz.info_arg())
        if kind == "sys.files":
            return await r.respond(fz.files_arg(r.arg))
        await r.respond(fz.json_value())
