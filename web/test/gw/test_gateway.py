"""Шлюз-посредник сам по себе: протокол, пульт теста, симуляторы. Клиент —
aiohttp вместо страницы."""
import asyncio
import base64
import json
import pathlib

import aiohttp
import pytest

from gw import TestGateway, protocol
from gw.fuzz import Fuzz
from gw.sim import (DeviceSim, UnsupportedFunction, fs_path_sanitize, mb_frame_accepted,
                    mb_request_frame, mb_response_arg, rx_frames, uart_apply, with_crc)

ROOT = pathlib.Path(__file__).resolve().parents[3]
FLASH = ROOT / "main" / "flash_data"


@pytest.fixture
async def gw():
    async with TestGateway(FLASH) as g:
        yield g
        assert not g.errors, f"исключения в шлюзе: {g.errors!r}"


@pytest.fixture
async def ws(gw):
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(gw.ws_url) as w:
            yield w


async def recv(ws, timeout=2):
    return json.loads((await ws.receive(timeout=timeout)).data)


# ── протокол ─────────────────────────────────────────────────────────────────

def test_encode_sid_hex_and_status():
    assert protocol.encode("echo", 1, arg={"a": 1}) == '{"FID":"echo","SID":"0x00000001","ARG":{"a":1}}'
    assert protocol.encode("x", None, sta=protocol.STA_NO_FID) == '{"FID":"x","STA":"0x80000002"}'


def test_decode_sid_number_or_hex_and_unsubscribe():
    assert protocol.decode('{"FID":"a","SID":"0x10","ARG":1}') == ("a", 16, True, 1)
    assert protocol.decode('{"FID":"a","SID":7}') == ("a", 7, False, None)


@pytest.mark.parametrize("frame,sta,fid", [
    ("not json", protocol.STA_BAD_REQ, ""),
    ("[1]", protocol.STA_BAD_REQ, ""),
    ('{"SID":1}', protocol.STA_NO_FID, ""),        # как api_core.c:784 — NO_FID
    ('{"FID":""}', protocol.STA_NO_FID, ""),
    ('{"FID":5}', protocol.STA_NO_FID, ""),
    ('{"FID":"a","SID":"zz"}', protocol.STA_BAD_REQ, "a"),   # плохой SID — с именем FID
])
def test_decode_rejects_like_core(frame, sta, fid):
    with pytest.raises(protocol.ProtocolError) as e:
        protocol.decode(frame)
    assert (e.value.sta, e.value.fid) == (sta, fid)


# ── пульт ────────────────────────────────────────────────────────────────────

async def test_expect_respond_push(gw, ws):
    await ws.send_str('{"FID":"uart2.rx","SID":5,"ARG":{"RDL":200}}')
    r = await gw.expect("uart2.rx")
    assert (r.sid, r.arg, r.has_arg) == (5, {"RDL": 200}, True)
    await r.status(protocol.STA_EXECUTING)
    assert await recv(ws) == {"FID": "uart2.rx", "SID": "0x00000005", "STA": "0x00000001"}
    await gw.push("uart2.rx", {"RX": "aGk="})             # рассылка прибора — без SID
    assert await recv(ws) == {"FID": "uart2.rx", "ARG": {"RX": "aGk="}}
    await gw.push("uart2.rx", {"RX": "aGk="}, sid=5)      # кадр конкретному вызову
    assert (await recv(ws))["SID"] == "0x00000005"


async def test_expect_picks_by_fid_and_match_keeps_others(gw, ws):
    for s in ('{"FID":"a","SID":1,"ARG":1}', '{"FID":"b","SID":2,"ARG":2}', '{"FID":"a","SID":3,"ARG":3}'):
        await ws.send_str(s)
    assert (await gw.expect("a", match=lambda r: r.arg == 3)).sid == 3
    assert (await gw.expect("b")).sid == 2
    assert (await gw.expect("a")).sid == 1
    await gw.expect_none(within=0.1)


async def test_expect_timeout_names_what_was_seen(gw, ws):
    await ws.send_str('{"FID":"other","SID":1}')
    with pytest.raises(AssertionError, match="other"):
        await gw.expect("wanted", timeout=0.2)


async def test_bad_frame_answered_bad_req(gw, ws):
    await ws.send_str("garbage")
    assert await recv(ws) == {"FID": "", "STA": "0x80000000"}
    await ws.send_str('{"FID":"x","SID":"bad"}')
    assert await recv(ws) == {"FID": "x", "STA": "0x80000000"}


async def test_route_exception_collected_not_lost(gw, ws):
    async def boom(g, r):
        raise RuntimeError("маршрут упал")
    gw.route("x", boom)
    await ws.send_str('{"FID":"x","SID":1}')
    for _ in range(50):
        if gw.errors:
            break
        await asyncio.sleep(0.01)
    assert [str(e) for e in gw.errors] == ["маршрут упал"]
    gw.errors.clear()


async def test_push_after_drop_does_not_raise(gw, ws):
    await gw.expect_connect()
    conns = list(gw.connections)
    await gw.drop()
    assert gw.connections == []
    await gw.push("uart2.rx", {"RX": "aGk="}, conn=conns[0])   # тихо пропадает


async def test_route_serves_instead_of_queue(gw, ws):
    gw.route("uart*", lambda g, r: r.respond({"routed": r.fid}))
    await ws.send_str('{"FID":"uart1.tx","SID":1,"ARG":"x"}')
    assert (await recv(ws))["ARG"] == {"routed": "uart1.tx"}
    await gw.expect_none(within=0.1)


async def test_drop_and_reconnect_seen(gw):
    async with aiohttp.ClientSession() as s:
        w1 = await s.ws_connect(gw.ws_url)
        c1 = await gw.expect_connect()
        await gw.drop()
        msg = await w1.receive(timeout=2)
        assert msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR)
        async with s.ws_connect(gw.ws_url):
            c2 = await gw.expect_connect(after=c1.id)
            assert c2.id > c1.id


async def test_static_with_index_and_no_escape(gw):
    async with aiohttp.ClientSession() as s:
        async with s.get(f"http://{gw.host}:{gw.port}/terminal/") as r:
            assert r.status == 200 and "espTerminal" in await r.text()
        async with s.get(f"http://{gw.host}:{gw.port}/../../CLAUDE.md") as r:
            assert r.status == 404
    assert gw.url("terminal/").endswith("/terminal/?gw=ws%3A%2F%2F127.0.0.1%3A" + str(gw.port) + "%2Fapi")


# ── симуляторы ───────────────────────────────────────────────────────────────

def test_mb_frames_match_rtu():
    # эталон: 01 03 00 64 00 04 + CRC — чтение 4 регистров с 100
    assert mb_request_frame({"ADR": 1, "FN": 3, "RA": 100, "RVC": 4}) == with_crc(bytes.fromhex("010300640004"))
    assert mb_request_frame({"ADR": 1, "FN": 16, "RA": 5, "RD": [1, 0x203]}) == \
        with_crc(bytes.fromhex("0110000500020400010203"))
    with pytest.raises(UnsupportedFunction):
        mb_request_frame({"ADR": 1, "FN": 99})
    with pytest.raises(ValueError):
        mb_request_frame({"FN": 3})


def test_mb_response_ra_from_request_and_errors():
    resp = bytes.fromhex("0103040001ffff")
    assert mb_response_arg(resp, {"RA": 100}) == \
        {"ADR": 1, "FN": 3, "CV": 0, "RA": 100, "RC": 2, "ERR": 0, "RD": [1, 0xFFFF]}
    exc = mb_response_arg(bytes.fromhex("018302"), {"RA": 9})
    assert (exc["ERR"], exc["CV"], exc["RD"]) == (1, 2, [])


def test_fs_path_like_firmware():
    assert fs_path_sanitize("//regmaps///x/") == "/regmaps/x"
    assert fs_path_sanitize("/") == "/"
    for bad in ("regmaps", "/a/../b", "/./a", "", None):
        assert fs_path_sanitize(bad) is None


async def test_sim_modbus_reads_virtual_innovert(gw, ws):
    DeviceSim(gw, uart1="loop", uart2="innovert").install()
    await ws.send_str('{"FID":"uart2.modbus","SID":2,"ARG":{"FN":3,"ADR":1,"RA":100,"RVC":2}}')
    arg = (await recv(ws))["ARG"]
    assert (arg["ERR"], arg["RA"], arg["RD"][0]) == (0, 100, 500)   # PB00 = 50.0 Гц


async def test_sim_modbus_silence_is_driver_exception_0x0b(gw, ws):
    # прибор молчит: драйвер сам отвечает исключением 0x0B (ModBus.c:452), не ERR 4
    DeviceSim(gw, uart1="loop", uart2="innovert").install()
    await ws.send_str('{"FID":"uart2.modbus","SID":3,"ARG":{"FN":3,"ADR":9,"RA":7,"RVC":1,"AWT":50}}')
    assert (await recv(ws))["ARG"] == {"ADR": 9, "FN": 3, "CV": 11, "RA": 7, "RC": 0, "ERR": 1, "RD": []}


async def test_sim_modbus_arg_errors(gw, ws):
    DeviceSim(gw, uart1="loop", uart2="loop").install()
    await ws.send_str('{"FID":"uart2.modbus","SID":1,"ARG":{"FN":3}}')
    assert (await recv(ws))["ARG"] == {"ERR": 2}                     # не разобран
    await ws.send_str('{"FID":"uart2.modbus","SID":2,"ARG":{"FN":99,"ADR":1}}')
    assert (await recv(ws))["ARG"] == {"ERR": 3}                     # кадр не собрать


async def test_sim_modbus_queue_one_on_line_plus_8_waiting(gw, ws):
    # очередь считает только ждущих: 1 на линии + 8 ждут, «занято» — десятому
    DeviceSim(gw, uart1="loop", uart2="loop").install()
    for i in range(10):                                # петля молчит: все ждут AWT
        await ws.send_str(json.dumps({"FID": "uart2.modbus", "SID": i,
                                      "ARG": {"FN": 3, "ADR": 1, "RA": 0, "RVC": 1, "AWT": 300}}))
    first = await recv(ws)
    assert first == {"FID": "uart2.modbus", "SID": "0x00000009", "ARG": {"ERR": 5}}


async def test_sim_config_like_firmware(gw):
    """Без ARG — подписка; ARG без ключей ({RDL}) — ответ состоянием, НЕ подписка;
    смена — рассылка без SID всем подписчикам и применившему."""
    DeviceSim(gw, uart1="loop", uart2="loop").install()
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(gw.ws_url) as a, s.ws_connect(gw.ws_url) as b, \
                s.ws_connect(gw.ws_url) as c:
            await b.send_str('{"FID":"uart1.config","SID":7}')              # подписка
            assert (await recv(b))["STA"] == "0x00000001"
            assert (await recv(b))["ARG"]["BR"] == 115200
            await c.send_str('{"FID":"uart1.config","SID":8,"ARG":{"RDL":2000}}')
            assert await recv(c) == {"FID": "uart1.config", "SID": "0x00000008",
                                     "ARG": {"BR": 115200, "WL": 1, "PAR": 0, "SB": 1,
                                             "MODE": 0, "IDLE_CH": 4}}

            await a.send_str('{"FID":"uart1.config","SID":1,"ARG":{"BR":9600,"WL":7}}')
            cnf = {"BR": 9600, "WL": 0, "PAR": 0, "SB": 1, "MODE": 0, "IDLE_CH": 4}
            assert await recv(a) == {"FID": "uart1.config", "SID": "0x00000001", "ARG": cnf}
            assert await recv(a) == {"FID": "uart1.config", "ARG": cnf}   # своя рассылка
            assert await recv(b) == {"FID": "uart1.config", "ARG": cnf}   # подписчик
            with pytest.raises(asyncio.TimeoutError):
                await recv(c, timeout=0.3)                                 # не подписан

            await a.send_str('{"FID":"uart1.config","SID":2,"ARG":{"BR":9600}}')
            assert (await recv(a))["SID"] == "0x00000002"
            with pytest.raises(asyncio.TimeoutError):                      # то же — не будим
                await recv(b, timeout=0.3)


def test_uart_apply_rejects_like_parse_uart_params():
    base = {"BR": 115200, "WL": 1, "PAR": 0, "SB": 1, "MODE": 0, "IDLE_CH": 4}
    assert uart_apply(base, {"WL": 5, "BR": 10, "MODE": 7, "IDLE_CH": 0}) == base
    assert uart_apply(base, {"WL": 8, "BR": 500000, "MODE": 2, "IDLE_CH": 255}) == \
        {**base, "BR": 500000, "MODE": 2, "IDLE_CH": 255}
    # gw_json_int берёт только целые; PAR и SB — двухбитные поля
    assert uart_apply(base, {"BR": "9600", "MODE": True, "IDLE_CH": 1.5}) == base
    assert uart_apply(base, {"PAR": 6, "SB": -1}) == {**base, "PAR": 2, "SB": 3}


async def test_sim_rx_subscriptions_per_sid_and_loopback(gw, ws):
    DeviceSim(gw).install()
    for sid in (4, 6):                                 # две подписки на одном соединении
        await ws.send_str('{"FID":"uart0.rx","SID":%d,"ARG":{"RDL":200}}' % sid)
        assert (await recv(ws))["STA"] == "0x00000001"
    await ws.send_str('{"FID":"uart0.rx","SID":99}')   # отписка чужого SID — подписки живы
    assert (await recv(ws))["STA"] == "0x00000002"
    await ws.send_str('{"FID":"uart0.tx","SID":5,"ARG":"' + base64.b64encode(b"ping").decode() + '"}')
    assert (await recv(ws))["ARG"] == {"written": 4, "left": 0, "offer": 4}
    rx = {"FID": "uart0.rx", "ARG": {"RX": base64.b64encode(b"ping").decode()}}
    assert [await recv(ws), await recv(ws)] == [rx, rx]          # по кадру на подписку
    await ws.send_str('{"FID":"uart0.rx","SID":4}')
    assert (await recv(ws))["STA"] == "0x00000002"


async def test_sim_tx_short_arg_no_reply(gw, ws):
    DeviceSim(gw).install()
    await ws.send_str('{"FID":"uart0.tx","SID":1,"ARG":"ab"}')
    await ws.send_str('{"FID":"uart0.tx","SID":2}')
    with pytest.raises(asyncio.TimeoutError):
        await recv(ws, timeout=0.3)


async def test_sim_files_like_firmware(gw, ws):
    DeviceSim(gw).install()
    await ws.send_str('{"FID":"sys.files","SID":1,"ARG":{"PATH":"//regmaps/"}}')
    arg = (await recv(ws))["ARG"]
    assert (arg["STA"], arg["PATH"], arg["PARENT"]) == ("0x00000000", "/regmaps", "/")
    assert any(f["NAME"] == "suto_s111.jsonc" and f["DIR"] is False for f in arg["FILES"])
    await ws.send_str('{"FID":"sys.files","SID":2,"ARG":{"PATH":"/terminal/../regmaps"}}')
    arg = (await recv(ws))["ARG"]
    assert (arg["ERR"], arg["STA"]) == ("PATH", "0x80000003")


async def test_sim_unknown_fid_no_handler_only_with_catch_all(gw, ws):
    DeviceSim(gw).install()
    await ws.send_str('{"FID":"uart7.tx","SID":1,"ARG":"aaaa"}')
    assert (await recv(ws))["STA"] == "0x8000000E"
    await ws.send_str('{"FID":"sys.net","SID":2}')     # в тестах — ждёт expect()
    assert (await gw.expect("sys.net")).sid == 2
    DeviceSim(gw).install(catch_all=True)
    await ws.send_str('{"FID":"sys.net","SID":3}')
    assert (await recv(ws))["STA"] == "0x8000000E"


# ── фаззинг: входы интерфейсов ───────────────────────────────────────────────

def test_rx_frames_split_like_firmware():
    frames = rx_frames(b"a" * 5000)                  # 2048 + 2048 + 904
    assert [len(base64.b64decode(f.rstrip("#~"))) for f in frames] == [2048, 2048, 904]
    assert [f[-1] == "#" for f in frames] == [False, False, True]
    assert rx_frames(b"ab", "~") == [base64.b64encode(b"ab").decode() + "~"]
    assert rx_frames(b"ab", "") == [base64.b64encode(b"ab").decode()]
    assert rx_frames(b"", "~") == ["~"]
    with pytest.raises(ValueError):
        rx_frames(b"x", "!")


async def subscribe_rx(ws, port):
    await ws.send_str('{"FID":"uart%d.rx","SID":1,"ARG":{"RDL":200}}' % port)
    assert (await recv(ws))["STA"] == "0x00000001"


async def test_uart_rx_reaches_subscriber_raw_as_is(gw, ws):
    sim = DeviceSim(gw, uart1="loop", uart2="fuzz").install()
    await subscribe_rx(ws, 2)
    await sim.uart_rx(2, b"hi")
    assert await recv(ws) == {"FID": "uart2.rx", "ARG": {"RX": base64.b64encode(b"hi").decode() + "#"}}
    await sim.uart_rx_raw(2, "не base64~")
    assert (await recv(ws))["ARG"] == {"RX": "не base64~"}


async def test_push_raw_sends_text_unchanged(gw, ws):
    await gw.expect_connect()
    await gw.push_raw('{"FID":')
    assert (await ws.receive(timeout=2)).data == '{"FID":'


async def test_fuzz_port_feeds_rx_by_itself(gw, ws):
    DeviceSim(gw, uart1="loop", uart2="fuzz", fuzz_interval=0.01).install()
    await subscribe_rx(ws, 2)
    frame = await recv(ws)
    assert frame["FID"] == "uart2.rx" and "SID" not in frame


async def test_fuzz_port_tx_answers_from_generator_not_echo(gw, ws):
    sim = DeviceSim(gw, uart1="loop", uart2="fuzz", fuzz_seed=7).install()
    await subscribe_rx(ws, 2)
    expected = Fuzz("7:2").uart_data()
    assert expected                                    # seed 7 даёт непустой ответ
    await ws.send_str('{"FID":"uart2.tx","SID":5,"ARG":"' + base64.b64encode(b"ping").decode() + '"}')
    assert (await recv(ws))["ARG"]["written"] == 4
    assert (await recv(ws))["ARG"] == {"RX": rx_frames(expected)[0]}
    assert sim.ports[2].device is None


async def test_fuzz_port_modbus_every_reply_is_parsed_or_0x0b(gw, ws):
    DeviceSim(gw, uart1="loop", uart2="fuzz", fuzz_seed=1).install()
    kinds = set()
    for sid in range(60):
        await ws.send_str('{"FID":"uart2.modbus","SID":%d,"ARG":{"FN":3,"ADR":1,"RA":0,"RVC":2,"AWT":1}}' % sid)
        arg = (await recv(ws))["ARG"]
        if arg["ERR"] and arg["CV"] == 11:
            kinds.add("0x0B")
        elif arg["ERR"]:
            kinds.add("исключение")
        else:
            kinds.add("данные")
    assert kinds == {"0x0B", "исключение", "данные"}


async def test_responder_bad_crc_dropped_by_driver_as_0x0b(gw, ws):
    sim = DeviceSim(gw, uart1="loop", uart2="fuzz").install()
    good = with_crc(bytes([1, 3, 2, 0, 5]))
    sim.set_responder(2, lambda raw: good[:-1] + bytes([good[-1] ^ 1]))
    req = '{"FID":"uart2.modbus","SID":1,"ARG":{"FN":3,"ADR":1,"RA":4,"RVC":1,"AWT":1}}'
    await ws.send_str(req)
    assert (await recv(ws))["ARG"]["CV"] == 11
    sim.set_responder(2, lambda raw: good)
    await ws.send_str(req)
    assert (await recv(ws))["ARG"]["RD"] == [5]

    async def reply_to(frame):
        sim.set_responder(2, lambda raw: with_crc(bytes(frame)))
        await ws.send_str(req)
        return (await recv(ws))["ARG"]

    assert (await reply_to([1, 8, 0, 0, 0, 0]))["CV"] == 11     # функции нет в таблице драйвера
    assert (await reply_to([1, 6, 0, 0]))["CV"] == 11           # FN 6 — PDU короче 5 байт
    # счётчик байт драйвер не сверяет с длиной кадра: 40 байт обещано, 1 есть —
    # прошивка читает за концом кадра (см. issues), странице уходит RC 20
    arg = await reply_to([1, 3, 40, 0])
    assert (arg["ERR"], arg["RC"]) == (0, 20)


async def test_foreign_config_broadcasts_only_on_change(gw, ws):
    sim = DeviceSim(gw, uart1="loop", uart2="fuzz").install()
    await ws.send_str('{"FID":"uart2.config","SID":1}')
    assert (await recv(ws))["STA"] == "0x00000001"
    await recv(ws)                                     # состояние при подписке
    await sim.foreign_config(2, {"BR": 10})            # недопустимо — не применено
    await sim.foreign_config(2, {"BR": 9600})
    assert (await recv(ws)) == {"FID": "uart2.config", "ARG": {**sim.ports[2].cnf}}
    assert sim.ports[2].cnf["BR"] == 9600


def test_fuzz_same_seed_same_inputs():
    def run(seed):
        fz = Fuzz(seed)
        raw = mb_request_frame({"ADR": 1, "FN": 3, "RA": 0, "RVC": 4})
        return [fz.uart_transfer(), fz.rx_text(), fz.modbus_response(raw), fz.uart_config(), fz.api_frame()]
    assert run(3) == run(3)
    assert run(3) != run(4)


@pytest.mark.parametrize("fn", [1, 2, 3, 4, 5, 6, 15, 16])
def test_fuzz_modbus_valid_passes_driver_and_parses(fn):
    req = {"ADR": 1, "FN": fn, "RA": 10, "RVC": 5, "RD": [1, 0, 1, 1, 0]}
    resp = Fuzz(fn).modbus_valid(mb_request_frame(req))
    assert mb_frame_accepted(resp)
    assert mb_response_arg(resp, req)["ERR"] == 0


def test_fuzz_modbus_valid_too_many_registers_is_exception():
    raw = mb_request_frame({"ADR": 1, "FN": 3, "RA": 0, "RVC": 200})   # 400 байт не влезут
    resp = Fuzz(0).modbus_valid(raw)
    assert mb_frame_accepted(resp)
    assert mb_response_arg(resp, {"RA": 0}) == \
        {"ADR": 1, "FN": 3, "CV": 3, "RA": 0, "RC": 0, "ERR": 1, "RD": []}


async def test_fuzz_port_modbus_big_request_answered(gw, ws):
    DeviceSim(gw, uart1="loop", uart2="fuzz").install()
    for sid in range(10):
        await ws.send_str('{"FID":"uart2.modbus","SID":%d,"ARG":{"FN":3,"ADR":1,"RA":0,"RVC":200,"AWT":1}}' % sid)
        assert (await recv(ws))["ARG"]["FN"] == 3      # ответ есть; падения — в gw.errors


def test_fuzz_split_utf8_cuts_inside_chars_and_rejoins():
    parts = Fuzz(1).split_utf8("ёжик")
    data = b"".join(x for x, _ in parts)
    assert data.decode() == "ёжик" and [b for _, b in parts][-1] == "#"
    assert any(not (x.decode("utf-8", "ignore").encode() == x) for x, _ in parts)
