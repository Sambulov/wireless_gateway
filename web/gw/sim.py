"""Симуляторы прибора — маршруты TestGateway, отвечающие как прошивка.

Сверено с прошивкой (файл:строка — по состоянию на 9d65937):
  ядро       рассылка — всем активным вызовам FID и БЕЗ SID; в момент работы
             обработчика сам вызов-запрос тоже активен (api_core.c:507), поэтому
             применивший настройки получает свой ответ дважды: с SID и без;
             нет обработчика — NO_HANDLER 0x8000000E (api_core.c:494)
  uartN.modbus  ARG → кадр RTU → прибор (devices/virt_*) → ARG ответа
             (send_mb_frame); прибор молчит — драйвер сам отвечает исключением
             0x0B «устройство не ответило» через AWT (ModBus.c:452): ERR 1, CV 11;
             очередь — 8 ЖДУЩИХ плюс один на линии, сверх — {"ERR":5}
             (apih_modbus.c:171, :414); функция вне таблицы драйвера — {"ERR":3}
  uartN.config  без ARG — подписка: EXECUTING + состояние, вызов жив; ARG без
             ключей настроек (как {"RDL":…}) — ответ состоянием, вызов завершён,
             подписки нет; с ключами — применить, ответить, а если изменилось —
             разослать (apih_uart.c:577-611)
  uartN.rx   ARG — подписка (EXECUTING), без ARG — отписка этого SID (CANCELED);
             передача (tx) уходит прибору порта или петлёй, вернувшееся —
             подписчикам рассылкой {"RX":base64}
  uartN.tx   ARG короче 3 байт или без ARG — без ответа (apih_uart.c:619)
  uartN.echo {"E":0|1}
  sys.files  {STA, TOTAL, USED, PATH, PARENT, FILES} (apih_files.c:57-120);
             путь — абсолютный, без «.» и «..» (fs_path.c), иначе ERR PATH +
             STA 0x80000003
  sys.info   минимальный ответ (признак жизни у страниц)
  echo       ARG обратно

Где сознательно проще прошивки: FN 1/2/5/6/15 — по учебнику Modbus, а не как
pucModbusExtructFrameData (там RD — байты и переставленные байты, см. issues);
тайминг линии — время кадра + 3,5 символа.

    DeviceSim(gw, uart1="s111", uart2="innovert").install()
"""
import asyncio
import base64
import importlib.util
import pathlib
import random
import struct

from . import protocol

ROOT = pathlib.Path(__file__).resolve().parents[2]

MB_QUEUE_MAX = 8
MB_ERR_ARG, MB_ERR_START, MB_ERR_BUSY = 2, 3, 5
MB_DEFAULT_AWT_MS = 500
MB_AWT_MAX_MS = 60000
MB_EXC_NO_RESPONSE = 0x0B          # ModbusGatewayTargetDeviceFailedtoRespond

UART_DEFAULT = {"BR": 115200, "WL": 1, "PAR": 0, "SB": 1, "MODE": 0, "IDLE_CH": 4}
UART_KEYS = ("BR", "WL", "PAR", "SB", "MODE", "IDLE_CH")
UART_MAX_SPEED = 500000

SYS_OK, SYS_BAD_ARG = "0x00000000", "0x80000003"


# ── Modbus RTU ────────────────────────────────────────────────────────────────

def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def with_crc(frame: bytes) -> bytes:
    return frame + struct.pack("<H", crc16(frame))


class UnsupportedFunction(ValueError):
    """Код функции вне таблицы драйвера: прошивка отвечает {"ERR":3}."""


def mb_request_frame(arg: dict) -> bytes:
    """ARG запроса шлюза → кадр RTU. ValueError — ARG не разобран ({"ERR":2}),
    UnsupportedFunction — разобран, но кадр не собрать ({"ERR":3})."""
    try:
        adr, fn = int(arg["ADR"]), int(arg["FN"])
        ra, rvc = int(arg.get("RA", 0)), int(arg.get("RVC", 0))
        rd = [int(v) for v in arg.get("RD", [])]
    except (KeyError, TypeError) as e:
        raise ValueError(str(e)) from e
    if not (0 <= adr <= 255 and 0 <= fn <= 127):
        raise ValueError("ADR/FN")
    if fn in (1, 2, 3, 4):
        body = struct.pack(">BBHH", adr, fn, ra, rvc)
    elif fn in (5, 6):
        body = struct.pack(">BBHH", adr, fn, ra, (rd[0] if rd else rvc) & 0xFFFF)
    elif fn == 16:
        data = b"".join(struct.pack(">H", v & 0xFFFF) for v in rd)
        body = struct.pack(">BBHHB", adr, fn, ra, len(rd), len(data)) + data
    elif fn == 15:
        bits = bytearray((len(rd) + 7) // 8)
        for i, v in enumerate(rd):
            if v:
                bits[i // 8] |= 1 << (i % 8)
        body = struct.pack(">BBHHB", adr, fn, ra, len(rd), len(bits)) + bytes(bits)
    else:
        raise UnsupportedFunction(fn)
    return with_crc(body)


def mb_response_arg(resp: bytes, req: dict) -> dict:
    """Кадр ответа прибора → ARG ответа шлюза (send_mb_frame): RA — из запроса,
    в ответе RTU на чтение адреса нет."""
    adr, fn = resp[0], resp[1]
    out = {"ADR": adr, "FN": fn & 0x7F, "CV": 0, "RA": int(req.get("RA", 0)),
           "RC": 0, "ERR": 0, "RD": []}
    if fn & 0x80:
        out.update(CV=resp[2], ERR=1)
        return out
    if fn in (3, 4):
        n = resp[2] // 2
        out["RD"] = list(struct.unpack(">%dH" % n, resp[3:3 + 2 * n]))
    elif fn in (1, 2):
        out["RD"] = [(b >> i) & 1 for b in resp[3:3 + resp[2]] for i in range(8)]
    elif fn in (5, 6):
        out["RD"] = [struct.unpack(">H", resp[4:6])[0]]
    out["RC"] = len(out["RD"])
    return out


def mb_no_response_arg(req: dict) -> dict:
    """Прибор молчал AWT: драйвер собирает исключение 0x0B из кадра запроса."""
    return {"ADR": int(req["ADR"]), "FN": int(req["FN"]), "CV": MB_EXC_NO_RESPONSE,
            "RA": int(req.get("RA", 0)), "RC": 0, "ERR": 1, "RD": []}


# ── sys.files ─────────────────────────────────────────────────────────────────

def fs_path_sanitize(p):
    """Как fs_path.c: абсолютный путь, слэши схлопнуты, «.» и «..» — отказ (None)."""
    if not isinstance(p, str) or not p.startswith("/"):
        return None
    segs = [s for s in p.split("/") if s]
    if any(s in (".", "..") for s in segs):
        return None
    return "/" + "/".join(segs)


def fs_parent(path):
    if path == "/":
        return None
    head = path.rsplit("/", 1)[0]
    return head or "/"


# ── Порты ─────────────────────────────────────────────────────────────────────

def load_device(kind: str, address: int = 1):
    """Прибор на порту: 'innovert', 's111' или 'loop' (None — петля)."""
    if kind == "loop":
        return None
    path, cls = {
        "innovert": ("devices/virt_innovert_freq/innovert_virtual.py", "Inovert"),
        "s111": ("devices/virt_suto_s111/s111_virtual.py", "S111"),
    }[kind]
    spec = importlib.util.spec_from_file_location("virt_" + kind, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, cls)(address=address)


class Port:
    def __init__(self, no, device):
        self.no = no
        self.device = device            # None — петля: передача возвращается в приём
        self.cnf = dict(UART_DEFAULT)
        self.echo = 0
        self.line = None                # asyncio.Lock — создаётся в цикле событий
        self.waiting = 0                # ждут линию (на линии — не в счёт)

    def frame_time(self, nbytes):
        bits = 11 if self.cnf.get("PAR") or self.cnf.get("SB") == 2 else 10
        return (nbytes + 3.5) * bits / max(1200, int(self.cnf.get("BR") or 115200))


def uart_apply(cnf, arg):
    """Ключи настроек из ARG → новые настройки; недопустимое значение — не
    применяется (parse_uart_params)."""
    new = dict(cnf)
    for k in UART_KEYS:
        if k not in arg:
            continue
        try:
            v = int(arg[k])
        except (TypeError, ValueError):
            continue
        if k == "WL":
            if v in (7, 0):
                new[k] = 0
            elif v in (8, 1):
                new[k] = 1
        elif k == "BR":
            if 50 <= v <= UART_MAX_SPEED:
                new[k] = v
        elif k == "IDLE_CH":
            if 1 <= v <= 255:
                new[k] = v
        elif k == "MODE":
            if v in (0, 1, 2):
                new[k] = v
        else:
            new[k] = v
    return new


class DeviceSim:
    def __init__(self, gw, uart1="s111", uart2="innovert", uart0="loop", addr=1,
                 latency_ms=0.0, drop=0.0):
        self.gw = gw
        self.ports = {0: Port(0, load_device(uart0, addr)),
                      1: Port(1, load_device(uart1, addr)),
                      2: Port(2, load_device(uart2, addr))}
        self.latency = latency_ms / 1000
        self.drop = drop
        self.calls = {}                 # FID → [(conn, sid)] — активные вызовы-подписки
        self._ticker = None

    def install(self, catch_all=False):
        """catch_all — на прочие FID отвечать NO_HANDLER, как прошивка (для
        ручной работы: иначе страница ждёт до своего таймаута). В тестах не
        включать: необслуженные запросы ждут gw.expect()."""
        g = self.gw
        if catch_all:
            g.route(lambda f: True, lambda gw, r: r.status(protocol.STA_NO_HANDLER))
        g.route("echo", lambda gw, r: r.respond(r.arg))
        g.route("sys.info", self.h_info)
        g.route("sys.files", self.h_files)
        g.route(lambda f: f.startswith("uart") and "." in f, self.h_uart)
        self._ticker = asyncio.ensure_future(self._tick())
        return self

    async def _tick(self):
        while True:
            for p in self.ports.values():
                if p.device is not None:
                    p.device.tick()
            await asyncio.sleep(0.1)

    def _exchange(self, port, raw):
        if port.device is None:
            return None
        resp = port.device.handle(raw)
        return None if resp and random.random() < self.drop else resp

    # ── вызовы-подписки и рассылка ──────────────────────────────────────────

    def _add_call(self, fid, conn, sid):
        lst = self.calls.setdefault(fid, [])
        if (conn, sid) not in lst:      # переопрос того же вызова — не новый
            lst.append((conn, sid))

    def _drop_call(self, fid, conn, sid):
        lst = self.calls.get(fid, [])
        if (conn, sid) in lst:
            lst.remove((conn, sid))

    async def _broadcast(self, fid, arg, extra=()):
        """Рассылка без SID каждому активному вызову FID (и вызовам из extra —
        тот, чей обработчик сейчас работает)."""
        targets = [c for c, _ in self.calls.get(fid, [])] + list(extra)
        for conn in targets:
            if conn in self.gw.connections:
                await conn.send(fid, None, arg=arg)

    # ── обработчики ─────────────────────────────────────────────────────────

    async def h_info(self, gw, r):
        await r.respond({"STA": SYS_OK, "UPTIME": 0, "HEAP": 100000})

    async def h_files(self, gw, r):
        req = r.arg.get("PATH") if isinstance(r.arg, dict) else None
        if not req:
            req = "/"
        out = {"STA": SYS_OK, "TOTAL": 2_162_688, "USED": 0}
        path = fs_path_sanitize(req)
        if path is None:
            out.update(ERR="PATH", STA=SYS_BAD_ARG)
            return await r.respond(out)
        out["PATH"] = path
        parent = fs_parent(path)
        if parent:
            out["PARENT"] = parent
        d = (gw.root / path.lstrip("/")).resolve()
        if not d.is_relative_to(gw.root) or not d.is_dir():
            out.update(FILES=[], ERR="FS", STA=SYS_BAD_ARG)
            return await r.respond(out)
        out["FILES"] = [{"NAME": e.name, "SIZE": 0 if e.is_dir() else e.stat().st_size,
                         "DIR": e.is_dir()}
                        for e in sorted(d.iterdir()) if not e.name.startswith(".")]
        await r.respond(out)

    async def h_uart(self, gw, r):
        name, act = r.fid.split(".", 1)
        port = self.ports.get(int(name[4:])) if name[4:].isdigit() else None
        h = {"modbus": self.h_modbus, "config": self.h_config, "rx": self.h_rx,
             "tx": self.h_tx, "echo": self.h_echo}.get(act)
        if port is None or h is None or (act == "modbus" and port.no == 0):
            return await r.status(protocol.STA_NO_HANDLER)
        if port.line is None:
            port.line = asyncio.Lock()
        await h(port, r)

    async def h_modbus(self, port, r):
        arg = r.arg if isinstance(r.arg, dict) else {}
        try:
            awt = int(arg.get("AWT", MB_DEFAULT_AWT_MS))
            if not 0 < awt <= MB_AWT_MAX_MS:
                awt = MB_DEFAULT_AWT_MS
            raw = mb_request_frame(arg)
        except UnsupportedFunction:
            return await r.respond({"ERR": MB_ERR_START})
        except (ValueError, TypeError):
            return await r.respond({"ERR": MB_ERR_ARG})
        if port.waiting >= MB_QUEUE_MAX:
            return await r.respond({"ERR": MB_ERR_BUSY})
        port.waiting += 1
        acquired = False
        try:
            await port.line.acquire()
            acquired = True
            port.waiting -= 1
            await asyncio.sleep(port.frame_time(len(raw)) + self.latency)
            resp = self._exchange(port, raw)
            if resp is None:
                await asyncio.sleep(awt / 1000)
                return await r.respond(mb_no_response_arg(arg))
            await asyncio.sleep(port.frame_time(len(resp)))
        finally:
            if acquired:
                port.line.release()
            else:
                port.waiting -= 1
        await r.respond(mb_response_arg(resp, arg))

    async def h_config(self, port, r):
        if not r.has_arg:
            # подписка: вызов остаётся живым, кадры — рассылкой
            self._add_call(r.fid, r.conn, r.sid)
            await r.status(protocol.STA_EXECUTING)
            return await r.respond(dict(port.cnf))
        if not isinstance(r.arg, dict):
            return await r.respond(dict(port.cnf))      # не разобран — состояние
        before = port.cnf
        port.cnf = uart_apply(before, r.arg)
        await r.respond(dict(port.cnf))
        if port.cnf != before:
            await self._broadcast(r.fid, dict(port.cnf), extra=[r.conn])

    async def h_rx(self, port, r):
        if not r.has_arg:
            self._drop_call(r.fid, r.conn, r.sid)
            return await r.status(protocol.STA_CANCELED)
        self._add_call(r.fid, r.conn, r.sid)
        await r.status(protocol.STA_EXECUTING)

    async def h_tx(self, port, r):
        if not r.has_arg or not isinstance(r.arg, str) or len(r.arg) <= 2:
            return                       # прошивка молчит (apih_uart.c:619)
        try:
            data = base64.b64decode(r.arg, validate=True)
        except ValueError:
            data = b""
        if not data:
            return await r.respond({"written": 0})
        await r.respond({"written": len(data), "left": 0, "offer": len(data)})
        async with port.line:
            await asyncio.sleep(port.frame_time(len(data)) + self.latency)
            back = data if port.device is None else self._exchange(port, data)
        if back:
            await self._broadcast(f"uart{port.no}.rx", {"RX": base64.b64encode(back).decode()})

    async def h_echo(self, port, r):
        if isinstance(r.arg, dict) and "E" in r.arg:
            port.echo = 1 if r.arg["E"] else 0
        await r.respond({"E": port.echo})
