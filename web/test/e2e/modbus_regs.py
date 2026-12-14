"""Ответы на uartN.modbus по таблице регистров теста.

Прибор не моделируется: тест сам кладёт слова по адресам ({адрес: значение},
значение уходит в RD как есть — можно и не слово) и смотрит, где страница их
показала. Ответ — по форме прошивки (main/apih_modbus.c send_mb_frame):
{ADR, FN, CV, RA, RC, ERR, RD}; RA — из запроса. Запись (FN 6/16) кладётся в
таблицу и в writes.

    regs = ModbusRegs(gw, {10: 1234})
    regs.error = 2          # следующие ответы — исключение Modbus с этим кодом
    regs.error = 11         # молчание прибора: так его отдаёт драйвер шлюза (ModBus.c, 0x0B)
    regs.answer = {"ERR": 5}            # ответ как есть: отказ шлюза до линии (send_mb_error)
    regs.read_answer = {"ERR": 5}       # то же, только на чтение (FN 3)
    regs.only = {20}                    # error/answer/read_answer/silent/status — только для этих RA,
                                        # фоновый опрос остальных идёт как обычно
    regs.default = 0x1111               # слово по адресам, которых нет в regs
    regs.status = protocol.STA_NO_HANDLER   # отказ ядра: STA вместо ARG
    regs.silent = True      # не отвечать вовсе (молчит сам шлюз)
    regs.shape = fn         # ответ на чтение — через fn(out) → out (RD не массив…)
"""
import pathlib

from gw import protocol
from gw.files import SYS_OK

MAP_NAME = "test_device.jsonc"
MAP_TEXT = (pathlib.Path(__file__).parent / "data" / MAP_NAME).read_text(encoding="utf-8")


class ModbusRegs:
    def __init__(self, gw, regs=None, port=2):
        self.regs = dict(regs or {})
        self.requests, self.reads, self.writes, self.configs = [], [], [], []
        self.error = None
        self.answer = self.read_answer = self.status = None
        self.only = None
        self.default = 0
        self.silent = False
        self.shape = None
        gw.route(f"uart{port}.modbus", self._modbus)
        gw.route(f"uart{port}.config", self._config)

    async def _config(self, gw, req):
        self.configs.append(req.arg)
        await req.respond(req.arg if isinstance(req.arg, dict) else {})

    async def _modbus(self, gw, req):
        a = req.arg if isinstance(req.arg, dict) else {}
        self.requests.append(a)
        fn, ra, rvc = a.get("FN"), a.get("RA", 0), a.get("RVC", 0)
        hit = self.only is None or ra in self.only
        if self.silent and hit:
            return
        if self.status is not None and hit:
            await req.status(self.status)
            return
        if hit and (self.answer is not None or (fn == 3 and self.read_answer is not None)):
            if fn == 3:
                self.reads.append((ra, rvc))
            await req.respond(self.answer if self.answer is not None else self.read_answer)
            return
        out = {"ADR": a.get("ADR"), "FN": fn, "CV": 0, "RA": ra, "RC": 0, "ERR": 0, "RD": []}
        if self.error is not None and hit:
            await req.respond({**out, "ERR": 1, "CV": self.error})
            return
        if fn == 3:
            self.reads.append((ra, rvc))
            out["RD"] = [self.regs.get(ra + i, self.default) for i in range(rvc)]
            out["RC"] = rvc
            if self.shape:
                out = self.shape(out)
        elif fn == 6:
            self.writes.append((ra, [rvc]))
            self.regs[ra] = rvc
        elif fn == 16:
            words = list(a.get("RD") or [])
            self.writes.append((ra, words))
            for i, w in enumerate(words):
                self.regs[ra + i] = w
        await req.respond(out)


def map_listing(sta=SYS_OK, files=None, text=MAP_TEXT, **extra):
    """Ответ sys.files на /regmaps как у прошивки: STA в каждом ответе."""
    if files is None:
        files = [{"NAME": MAP_NAME, "SIZE": len(text.encode()), "DIR": False}]
    return {"STA": sta, "TOTAL": 2_162_688, "USED": 0, "PATH": "/regmaps", "PARENT": "/",
            "FILES": files, **extra}


def serve_map(gw, sta=SYS_OK, text=MAP_TEXT, **extra):
    """Карта теста в /regmaps и ответ на sys.files с ней (extra — лишние поля ответа;
    text — своя карта, например с тем, что валидатор карт не пропустил бы)."""
    gw.files[f"regmaps/{MAP_NAME}"] = text

    async def files(gw_, req):
        await req.respond(map_listing(sta, text=text, **extra))
    gw.route("sys.files", files)
