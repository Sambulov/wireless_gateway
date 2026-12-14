"""Шлюз-посредник сам по себе: протокол, пульт теста, симуляторы. Клиент —
aiohttp вместо страницы."""
import asyncio
import base64
import json
import pathlib

import aiohttp
import pytest

from gw import TestGateway, protocol
from gw.fuzz import Fuzz, FuzzGateway, rx_frames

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


async def test_files_overlay_served_over_root_without_cache(gw):
    gw.files["regmaps/t.jsonc"] = '{"format": "modbus-regmap/1.0"} // карта'
    gw.files["index.html"] = "подмена"
    base = f"http://{gw.host}:{gw.port}"
    async with aiohttp.ClientSession() as s:
        async with s.get(f"{base}/regmaps/t.jsonc") as r:
            assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
            assert await r.text() == gw.files["regmaps/t.jsonc"]
        async with s.get(f"{base}/index.html") as r:
            assert await r.text() == "подмена"                  # поверх файла из root
        async with s.get(f"{base}/regmaps/other.jsonc") as r:
            assert r.status == 404


# ── фаззинг ──────────────────────────────────────────────────────────────────

UART_REQUESTS = [
    '{"FID":"uart2.rx","SID":1,"ARG":{"RDL":200}}',
    '{"FID":"uart2.config","SID":2}',
    '{"FID":"uart2.config","SID":3,"ARG":{"BR":9600,"WL":8}}',
    '{"FID":"uart2.tx","SID":4,"ARG":"aGVsbG8="}',
    '{"FID":"uart1.modbus","SID":5,"ARG":{"ADR":1,"FN":3,"RA":0,"RVC":4}}',
    '{"FID":"uart1.modbus","SID":6,"ARG":"мусор"}',
    '{"FID":"uart2.echo","SID":7,"ARG":{"E":1}}',
    '{"FID":"sys.info","SID":8}',
    '{"FID":"sys.files","SID":9,"ARG":{"PATH":"/regmaps"}}',
    '{"FID":"echo","SID":10,"ARG":[1,2]}',
    '{"FID":"какой-то.fid","SID":11,"ARG":{}}',
]


async def frames(ws, within=0.3):
    """Всё, что пришло за within секунд."""
    out = []
    end = asyncio.get_running_loop().time() + within
    while (left := end - asyncio.get_running_loop().time()) > 0:
        try:
            out.append((await ws.receive(timeout=left)).data)
        except asyncio.TimeoutError:
            break
    return out


async def exchange(gw, seed, noise):
    FuzzGateway(gw, seed=seed, noise=noise, delay_max=0.05).install()
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(gw.ws_url) as ws:
            got = []
            for text in UART_REQUESTS:
                await ws.send_str(text)
                got.append(await frames(ws, 0.15))
            return got


async def test_fuzz_shaped_replies_without_noise(gw, ws):
    FuzzGateway(gw, seed=1, noise=0, delay_max=0).install()
    by_fid = {}
    for text in UART_REQUESTS:
        await ws.send_str(text)
        for f in await frames(ws, 0.1):
            by_fid.setdefault(json.loads(f)["FID"], []).append(json.loads(f))
    assert by_fid["uart2.rx"][0] == {"FID": "uart2.rx", "SID": "0x00000001", "STA": "0x00000001"}
    assert all(set(f["ARG"]) & {"BR", "WL", "PAR"} for f in by_fid["uart2.config"])
    mb = by_fid["uart1.modbus"][0]["ARG"]
    assert (mb.get("ADR"), mb.get("FN")) == (1, 3) or not {"ADR", "FN"} <= set(mb)   # mutate мог убрать
    assert by_fid["echo"][0]["ARG"] == [1, 2]
    assert "какой-то.fid" in by_fid


@pytest.mark.parametrize("seed", range(8))
async def test_fuzz_any_request_handled_without_gateway_errors(seed):
    async with TestGateway(FLASH) as g:
        await exchange(g, seed, noise=0.5)
        assert not g.errors


async def test_fuzz_same_seed_same_replies():
    async def run(seed):
        async with TestGateway(FLASH) as g:
            return await exchange(g, seed, noise=0.5)
    assert await run(3) == await run(3)
    assert await run(3) != await run(4)


async def test_feed_pushes_on_fids_the_page_called(gw, ws):
    fz = FuzzGateway(gw, seed=0, noise=0, delay_max=0).install()
    await ws.send_str('{"FID":"uart2.rx","SID":1,"ARG":{"RDL":200}}')
    await frames(ws, 0.1)
    await fz.feed()
    frame = json.loads((await ws.receive(timeout=2)).data)
    assert frame["FID"] == "uart2.rx" and "SID" not in frame and isinstance(frame["ARG"]["RX"], str)


async def test_feed_by_interval(gw, ws):
    FuzzGateway(gw, seed=0, noise=0, interval=0.01, delay_max=0).install()
    await ws.send_str('{"FID":"uart2.config","SID":1}')
    got = [json.loads(f) for f in await frames(ws, 0.2)]
    assert sum(1 for f in got if "SID" not in f) >= 2


async def test_feeds_limits_frames_without_request(gw, ws):
    fz = FuzzGateway(gw, seed=0, noise=0, delay_max=0, feeds=lambda f: f.endswith(".rx")).install()
    for text in ('{"FID":"uart2.rx","SID":1,"ARG":{"RDL":200}}', '{"FID":"uart2.config","SID":2}'):
        await ws.send_str(text)
    await frames(ws, 0.1)
    await fz.feed()
    assert [json.loads(f)["FID"] for f in await frames(ws, 0.2)] == ["uart2.rx"]


async def test_rx_sends_bytes_as_firmware_frames(gw, ws):
    fz = FuzzGateway(gw).install()
    await gw.expect_connect()
    await fz.rx("uart2.rx", b"hi", "~")
    assert await recv(ws) == {"FID": "uart2.rx", "ARG": {"RX": base64.b64encode(b"hi").decode() + "~"}}


def test_fuzz_generators_same_seed_same_data():
    def run(seed):
        fz = Fuzz(seed)
        return [fz.rx_text(), fz.config_arg({"BR": 1}), fz.modbus_arg({"FN": 4, "RVC": 3}),
                fz.files_arg({}), fz.api_frame(), fz.json_value()]
    assert run(3) == run(3)
    assert run(3) != run(4)


def test_modbus_arg_mostly_follows_request():
    fz = Fuzz(0)
    ok = [a for a in (fz.modbus_arg({"ADR": 7, "FN": 4, "RA": 10, "RVC": 3}) for _ in range(200))
          if a.get("ERR") == 0 and isinstance(a.get("RD"), list)]
    assert len(ok) > 80
    assert sum(1 for a in ok if a.get("ADR") == 7 and len(a["RD"]) == 3) > len(ok) // 2


def test_rx_frames_split_like_firmware():
    frames = rx_frames(b"a" * 5000)                  # 2048 + 2048 + 904
    assert [len(base64.b64decode(f.rstrip("#~"))) for f in frames] == [2048, 2048, 904]
    assert [f[-1] == "#" for f in frames] == [False, False, True]
    assert rx_frames(b"ab", "~") == [base64.b64encode(b"ab").decode() + "~"]
    assert rx_frames(b"ab", "") == [base64.b64encode(b"ab").decode()]
    assert rx_frames(b"", "~") == ["~"]
    with pytest.raises(ValueError):
        rx_frames(b"x", "!")


async def test_push_raw_sends_text_unchanged(gw, ws):
    await gw.expect_connect()
    await gw.push_raw('{"FID":')
    assert (await ws.receive(timeout=2)).data == '{"FID":'


def test_fuzz_split_utf8_cuts_inside_chars_and_rejoins():
    parts = Fuzz(1).split_utf8("ёжик")
    data = b"".join(x for x, _ in parts)
    assert data.decode() == "ёжик" and [b for _, b in parts][-1] == "#"
    assert any(not (x.decode("utf-8", "ignore").encode() == x) for x, _ in parts)
