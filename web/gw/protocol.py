"""Протокол шлюза — то, что видит веб-страница (api/src/api_core.c, api/include/api.h).

Запрос:   {"FID":"<имя>", "SID":<число|"0x…">, "ARG":<json>}  — ARG может не быть
Ответ:    {"FID":"<имя>", "SID":"0x%08x", "ARG":<json>}  или  {..., "STA":"0x%08X"}
Рассылка: {"FID":"<имя>", "ARG":<json>} — БЕЗ SID (api_call_group_fid_data):
          номер подписки клиент знает сам.
"""
import json

STA_COMPLETE = 0x00000000
STA_EXECUTING = 0x00000001
STA_CANCELED = 0x00000002
STA_BUSY = 0x00000003
STA_BAD_REQ = 0x80000000
STA_NO_FID = 0x80000002
STA_BAD_ARG = 0x80000003
STA_TIMEOUT = 0x80000005
STA_NO_HANDLER = 0x8000000E


class ProtocolError(ValueError):
    """Кадр отвергнут ядром: ответ — статус sta с этим FID ("" — FID не разобран)."""

    def __init__(self, sta, fid=""):
        super().__init__(f"0x{sta:08X} {fid!r}")
        self.sta, self.fid = sta, fid


def sid_text(sid):
    return None if sid is None else "0x%08x" % (sid & 0xFFFFFFFF)


def parse_sid(v):
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("SID")
    return int(v, 0) if isinstance(v, str) else int(v)


def encode(fid, sid, arg=None, sta=None):
    msg = {"FID": fid}
    if sid is not None:
        msg["SID"] = sid_text(sid)
    if sta is not None:
        msg["STA"] = "0x%08X" % sta
    else:
        msg["ARG"] = arg
    return json.dumps(msg, separators=(",", ":"), ensure_ascii=False)


def decode(text):
    """Кадр клиента → (fid, sid, has_arg, arg). Отказ — ProtocolError, как у ядра
    (api_core.c): не JSON — BAD_REQ; нет FID — NO_FID; плохой SID — BAD_REQ с FID."""
    try:
        req = json.loads(text)
    except json.JSONDecodeError as e:
        raise ProtocolError(STA_BAD_REQ) from e
    if not isinstance(req, dict):
        raise ProtocolError(STA_BAD_REQ)
    fid = req.get("FID")
    if not isinstance(fid, str) or not fid:
        raise ProtocolError(STA_NO_FID)
    try:
        sid = parse_sid(req.get("SID"))
    except (TypeError, ValueError) as e:
        raise ProtocolError(STA_BAD_REQ, fid) from e
    return fid, sid, "ARG" in req, req.get("ARG")
