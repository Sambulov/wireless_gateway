"""suto_s111.html в Chrome: опрос измерений SUTO S111, сведения о приборе, запись
инструкций, настройка UART шлюза.

Прибор — таблица регистров теста (modbus_regs.py) на uart2.modbus: измерения —
float32 ABCD по адресам 1000…1069, сведения — 60…83, инструкции пишутся FN16 в 300.
Ожидаемые слова float считаются здесь же через struct (IEEE 754), а не страницей.
Значение, которое нельзя показать честно (не слово, NaN/±∞, месяц 13, битый
UTF-8), — «?»; неверный ввод — отказ с причиной, без подстановки «1» или «220».
"""
import struct

import pytest

from gw import protocol
from gw.fuzz import FuzzGateway
from modbus_regs import ModbusRegs

GARBAGE = ("undefined", "NaN", "Infinity", "[object", "null")


def f32(x):
    """float → два слова ABCD."""
    hi, lo = struct.unpack(">HH", struct.pack(">f", x))
    return [hi, lo]


def at(addr, words):
    return {addr + i: w for i, w in enumerate(words)}


def text_of(page, el_id):
    return page.evaluate(f"document.getElementById('{el_id}').textContent")


def text_is(el_id):
    return f"t => document.getElementById('{el_id}').textContent === t"


async def open_suto(page, gw, regs=None, port=2, clock=False):
    """Страница подключена, первый опрос показан."""
    dev = ModbusRegs(gw, regs, port=port)
    if clock:
        await page.clock.install()
    await page.goto(gw.url("suto_s111.html"))
    await page.wait_for_function(text_is("ws-status"), arg="Подключено")
    if port == 2:
        await page.wait_for_function("document.getElementById('val-1000').textContent !== '—'")
    return dev


async def fill(page, el_id, value):
    await page.fill(f"#{el_id}", str(value))


# ── опрос ────────────────────────────────────────────────────────────────────

async def test_poll_request_and_info_read_once(page, gw):
    dev = await open_suto(page, gw)
    await page.wait_for_function("document.getElementById('dev-fw').textContent !== '—'")
    polls_before = len(dev.reads)
    await page.wait_for_timeout(1200)                       # ещё пара тактов
    assert dev.requests[0] == {"FN": 3, "ADR": 1, "RA": 1000, "RVC": 70, "AWT": 150}
    assert len(dev.reads) > polls_before                    # опрос идёт дальше
    assert dev.reads.count((60, 24)) == 1                   # сведения — один раз
    assert {r for r in dev.reads} == {(1000, 70), (60, 24)}


async def test_poll_goes_to_selected_port(page, gw):
    dev2 = await open_suto(page, gw)
    dev1 = ModbusRegs(gw, at(1000, f32(1.5)), port=1)
    await page.select_option("#uart-sel", "uart1.modbus")
    await page.wait_for_function(text_is("val-1000"), arg="1.500")
    assert dev1.reads and dev1.reads[0] == (1000, 70)
    assert dev2.reads                                       # до переключения — второй порт


async def test_mb_addr_used_in_poll(page, gw):
    dev = await open_suto(page, gw)
    await fill(page, "mb-addr", 247)
    await page.wait_for_timeout(1100)
    assert dev.requests[-1]["ADR"] == 247


# (класс, ввод) — опрос не уходит, причина в poll-msg
MB_ADDR_REFUSED = [
    ("за пределами: 0", "0"),
    ("за пределами: 248", "248"),
    ("за пределами: −1", "-1"),
    ("другой тип: пусто", ""),
    ("другой тип: дробное", "1.5"),
]


async def test_mb_addr_by_class_refused(page, gw):
    dev = await open_suto(page, gw)
    for kind, value in MB_ADDR_REFUSED:
        await fill(page, "mb-addr", value)
        await page.wait_for_function(text_is("poll-msg"), arg=f"MB адрес: «{value}» — нужно целое 1…247")
        before = len(dev.requests)
        await page.wait_for_timeout(1100)
        assert len(dev.requests) == before, kind
    await fill(page, "mb-addr", "1")                       # граница — опрос снова идёт
    await page.wait_for_function(text_is("poll-msg"), arg="")
    before = len(dev.requests)
    await page.wait_for_timeout(1100)
    assert len(dev.requests) > before and dev.requests[-1]["ADR"] == 1


# ── измерения по классам ─────────────────────────────────────────────────────
# (класс, слова в 1000…1001, текст «Ток фазы A»)
MEAS_CASES = [
    ("граница: 0", [0, 0], "0.000"),
    ("граница: максимум f32", [0x7F7F, 0xFFFF], "3.4028234663852886e+38"),
    ("граница: минимум f32", [0xFF7F, 0xFFFF], "-3.4028234663852886e+38"),
    ("граница: наименьшее денормализованное", [0, 1], "0.000"),
    ("внутри", f32(230.5), "230.500"),
    ("внутри: отрицательное", f32(-0.25), "-0.250"),
    ("за пределами: NaN", [0x7FC0, 0], "?"),
    ("за пределами: +∞", [0x7F80, 0], "?"),
    ("за пределами: −∞", [0xFF80, 0], "?"),
    ("за пределами слова: 65536", [65536, 0], "?"),
    ("за пределами слова: −1", [0, -1], "?"),
    ("другой тип: строка", ["16384", 0], "?"),
    ("другой тип: null", [None, 0], "?"),
    ("другой тип: true", [True, 0], "?"),
    ("другой тип: дробное", [1.5, 0], "?"),
]


@pytest.mark.parametrize("kind, words, text", MEAS_CASES, ids=[c[0] for c in MEAS_CASES])
async def test_measurement_by_class(page, gw, kind, words, text):
    dev = await open_suto(page, gw, at(1000, f32(2.0)))
    await page.wait_for_function(text_is("val-1000"), arg="2.000")   # другое значение — случай не «сам»
    dev.regs.update(at(1000, words))
    await page.wait_for_function(text_is("val-1000"), arg=text)
    assert await text_of(page, "val-1002") == "0.000"                 # сосед не задет


async def test_all_measurements_placed_by_address(page, gw):
    regs = {}
    for i, addr in enumerate(range(1000, 1070, 2)):
        regs.update(at(addr, f32(i + 0.5)))
    await open_suto(page, gw, regs)
    await page.wait_for_function(text_is("val-1068"), arg="34.500")
    for i, addr in enumerate(range(1000, 1070, 2)):
        assert await text_of(page, f"val-{addr}") == f"{i + 0.5:.3f}", addr


async def test_short_poll_answer_shows_question_marks(page, gw):
    dev = await open_suto(page, gw, at(1000, f32(1.0)) | at(1068, f32(50.0)))
    await page.wait_for_function(text_is("val-1068"), arg="50.000")
    dev.shape = lambda out: {**out, "RD": out["RD"][:10]} if out["RA"] == 1000 else out
    await page.wait_for_function(text_is("val-1068"), arg="?")        # не пришло — не старое
    # RD[:10] — слова 1000…1009: пара 1008/1009 целиком есть, 1010 уже нет
    assert await text_of(page, "val-1000") == "1.000"
    assert await text_of(page, "val-1008") == "0.000"
    assert await text_of(page, "val-1010") == "?"


@pytest.mark.parametrize("answer, why", [
    ({"ADR": 1, "FN": 3, "CV": 11, "RA": 1000, "RC": 0, "ERR": 1, "RD": []}, "прибор не ответил (CV 11)"),
    ({"ERR": 5}, "порт занят (ERR 5)"),
    ({"ERR": "constructor"}, "ошибка шлюза (ERR constructor)"),
])
async def test_poll_failure_reported_values_kept(page, gw, answer, why):
    dev = await open_suto(page, gw, at(1000, f32(1.0)))
    await page.wait_for_function(text_is("val-1000"), arg="1.000")
    dev.only, dev.answer = {1000}, answer
    await page.wait_for_function(text_is("poll-msg"), arg=f"Опрос: {why}")
    assert await text_of(page, "val-1000") == "1.000"       # прочитанное раньше не стирается
    dev.answer = None
    await page.wait_for_function(text_is("poll-msg"), arg="")


async def test_poll_refused_by_core_reported(page, gw):
    dev = await open_suto(page, gw)
    dev.only, dev.status = {1000}, protocol.STA_NO_HANDLER
    await page.wait_for_function(text_is("poll-msg"), arg="Опрос: шлюз отказал: нет обработчика (0x8000000E)")


# ── сведения о приборе по классам ────────────────────────────────────────────

MODEL = at(60, [0x5331, 0x3131])                    # "S111", дальше нули


def info(**kw):
    """Сведения: модель S111, S/N 123456, fw 1.2, 2026-12-14 15:01:42 — поверх kw."""
    regs = dict(MODEL)
    regs.update({70: 1, 71: 57920, 72: 0x0102, 75: 2026, 76: 0x0C0E, 77: 0x0F01, 78: 42})
    regs.update(kw.get("regs", {}))
    return regs


# (класс, регистры поверх info(), поле, текст)
INFO_CASES = [
    ("внутри", {}, "dev-model", "S111"),
    ("внутри", {}, "dev-serial", "123456"),
    ("внутри", {}, "dev-fw", "1.2"),
    ("внутри", {}, "dev-time", "2026-12-14 15:01:42"),
    ("модель: граница — пусто", at(60, [0, 0]), "dev-model", "—"),
    ("модель: UTF-8 кириллица", at(60, [0xD0A1, 0x3131]), "dev-model", "С11"),
    ("модель: битый UTF-8", at(60, [0xFF31, 0x3131]), "dev-model", "?"),
    ("модель: другой тип", {61: "11"}, "dev-model", "?"),
    ("S/N: граница 0", {70: 0, 71: 0}, "dev-serial", "0"),
    ("S/N: граница 2^32−1", {70: 0xFFFF, 71: 0xFFFF}, "dev-serial", "4294967295"),
    ("S/N: за пределами слова", {70: 65536}, "dev-serial", "?"),
    ("S/N: другой тип", {71: None}, "dev-serial", "?"),
    ("fw: граница", {72: 0xFFFF}, "dev-fw", "255.255"),
    ("fw: другой тип", {72: 1.5}, "dev-fw", "?"),
    ("время: граница", {75: 0, 76: 0x0101, 77: 0, 78: 0}, "dev-time", "0-01-01 00:00:00"),
    ("время: граница", {75: 65535, 76: 0x0C1F, 77: 0x173B, 78: 59}, "dev-time", "65535-12-31 23:59:59"),
    ("время: месяц 13", {76: 0x0D01}, "dev-time", "?"),
    ("время: месяц 0", {76: 0x0001}, "dev-time", "?"),
    ("время: день 32", {76: 0x0C20}, "dev-time", "?"),
    ("время: час 24", {77: 0x1800}, "dev-time", "?"),
    ("время: секунда 60", {78: 60}, "dev-time", "?"),
    ("время: другой тип", {75: "2026"}, "dev-time", "?"),
]


@pytest.mark.parametrize("kind, regs, field, text", INFO_CASES, ids=[f"{c[2]}: {c[0]}" for c in INFO_CASES])
async def test_device_info_by_class(page, gw, kind, regs, field, text):
    await open_suto(page, gw, info(regs=regs))
    await page.wait_for_function("document.getElementById('dev-fw').textContent !== '—'")
    assert await text_of(page, field) == text


async def test_short_info_answer_marks_missing_fields(page, gw):
    dev = ModbusRegs(gw, info())
    dev.shape = lambda out: {**out, "RD": out["RD"][:12]} if out["RA"] == 60 else out
    await page.goto(gw.url("suto_s111.html"))
    await page.wait_for_function(text_is("dev-fw"), arg="?")
    assert [await text_of(page, f) for f in ("dev-model", "dev-serial", "dev-time")] == ["S111", "123456", "?"]


async def test_info_retried_until_read(page, gw):
    dev = ModbusRegs(gw, info())
    dev.only, dev.error = {60}, 11
    await page.goto(gw.url("suto_s111.html"))
    await page.wait_for_function("document.getElementById('val-1000').textContent !== '—'")
    await page.wait_for_timeout(1100)
    assert await text_of(page, "dev-model") == "—"
    assert dev.reads.count((60, 24)) == 0 and sum(r["RA"] == 60 for r in dev.requests) >= 2
    dev.error = None
    await page.wait_for_function(text_is("dev-model"), arg="S111")
    await page.wait_for_timeout(1100)
    assert dev.reads.count((60, 24)) == 1


# ── запись инструкций ────────────────────────────────────────────────────────

async def wait_write_done(page):
    await page.wait_for_function("document.getElementById('wt-rtt').textContent !== '— мс'")
    return await text_of(page, "wt-rtt"), await page.get_attribute("#wt-rtt", "class")


async def test_sys_params_written(page, gw):
    dev = await open_suto(page, gw)
    await page.select_option("#cfg-wiring", "2")
    await page.select_option("#cfg-freq", "60")
    await fill(page, "cfg-vnom", 380)
    await page.click("text=Системные параметры (инстр. 1001) >> .. >> button")
    rtt, cls = await wait_write_done(page)
    assert rtt.endswith(" мс") and cls == "wt-val wt-rtt", rtt
    assert dev.writes == [(300, [1001, 2, 60, 380, 1, 0, 1, 0])]
    assert [r for r in dev.requests if r["FN"] == 16][0] == \
        {"FN": 16, "ADR": 1, "RA": 300, "RVC": 8, "RD": [1001, 2, 60, 380, 1, 0, 1, 0], "AWT": 2000}
    assert await text_of(page, "wt-recv") != "—"


async def test_comm_params_written(page, gw):
    dev = await open_suto(page, gw)
    await fill(page, "cfg-addr", 247)
    await page.select_option("#cfg-baud", "6")
    await page.select_option("#cfg-parity", "2")
    await page.select_option("#cfg-stop", "2")
    await page.click("text=Связь (инстр. 1210) >> .. >> button")
    await wait_write_done(page)
    assert dev.writes == [(300, [1210, 247, 6, 2, 2])]


# (класс, поле, ввод, сообщение) — записи нет
INPUT_REFUSED = [
    ("адрес: за пределами 0", "cfg-addr", "0", "Адрес устройства: «0» — нужно целое 1…247"),
    ("адрес: за пределами 248", "cfg-addr", "248", "Адрес устройства: «248» — нужно целое 1…247"),
    ("адрес: другой тип — пусто", "cfg-addr", "", "Адрес устройства: «» — нужно целое 1…247"),
    ("адрес: другой тип — дробное", "cfg-addr", "1.5", "Адрес устройства: «1.5» — нужно целое 1…247"),
    ("напряжение: за пределами 0", "cfg-vnom", "0", "Номин. напряжение: «0» — нужно целое 1…60000"),
    ("напряжение: за пределами 60001", "cfg-vnom", "60001", "Номин. напряжение: «60001» — нужно целое 1…60000"),
    ("напряжение: другой тип — пусто", "cfg-vnom", "", "Номин. напряжение: «» — нужно целое 1…60000"),
]
BUTTON = {"cfg-addr": "text=Связь (инстр. 1210) >> .. >> button",
          "cfg-vnom": "text=Системные параметры (инстр. 1001) >> .. >> button"}


async def test_config_input_by_class_refused(page, gw):
    dev = await open_suto(page, gw)
    for kind, field, value, text in INPUT_REFUSED:
        await page.evaluate("document.getElementById('cfg-msg').textContent = ''")
        await fill(page, field, value)
        await page.click(BUTTON[field])
        await page.wait_for_function(text_is("cfg-msg"), arg=text)
        assert dev.writes == [], kind
    await fill(page, "cfg-addr", "1")
    for field, value, words in [("cfg-vnom", "1", [1001, 0, 50, 1, 1, 0, 1, 0]),       # границы — пишутся
                                ("cfg-vnom", "60000", [1001, 0, 50, 60000, 1, 0, 1, 0]),
                                ("cfg-addr", "1", [1210, 1, 2, 0, 1]),
                                ("cfg-addr", "247", [1210, 247, 2, 0, 1])]:
        await fill(page, field, value)
        before = len(dev.writes)
        await page.click(BUTTON[field])
        await wait_write_done(page)
        assert dev.writes[before:] == [(300, words)], (field, value)
        assert await text_of(page, "cfg-msg") == ""


async def test_write_with_bad_mb_addr_refused(page, gw):
    dev = await open_suto(page, gw)
    await fill(page, "mb-addr", "0")
    await page.click(BUTTON["cfg-addr"])
    await page.wait_for_function(text_is("cfg-msg"), arg="MB адрес: «0» — нужно целое 1…247")
    assert dev.writes == []


@pytest.mark.parametrize("accept, words", [(True, [(300, [1301, 4])]), (False, [])])
async def test_reset_asks_confirmation(page, gw, accept, words):
    dev = await open_suto(page, gw)
    asked = []

    async def on_dialog(d):
        asked.append(d.message)
        await (d.accept() if accept else d.dismiss())
    page.once("dialog", on_dialog)
    await page.click("text=Сброс энергии")
    if accept:
        await wait_write_done(page)
    else:
        await page.wait_for_timeout(300)
    assert asked == ["Подтвердите сброс (тип 4)"]
    assert dev.writes == words


# (как отвечает прибор/шлюз на запись, текст в «RTT записи»)
WRITE_FAILS = [
    ("исключение прибора", dict(error=2), "недопустимый адрес (CV 2)"),
    ("молчание прибора", dict(error=11), "прибор не ответил (CV 11)"),
    ("отказ шлюза", dict(answer={"ERR": 5}), "порт занят (ERR 5)"),
    ("отказ ядра: занят", dict(status=protocol.STA_BUSY), "шлюз отказал: занят (0x00000003)"),
    ("отказ ядра: неизвестный", dict(status=0x80000077), "шлюз отказал: отказ (0x80000077)"),
]


@pytest.mark.parametrize("kind, how, text", WRITE_FAILS, ids=[c[0] for c in WRITE_FAILS])
async def test_write_failure_reported(page, gw, kind, how, text):
    dev = await open_suto(page, gw)
    dev.only = {300}
    for k, v in how.items():
        setattr(dev, k, v)
    await page.click(BUTTON["cfg-addr"])
    rtt, cls = await wait_write_done(page)
    assert (rtt, cls) == (text, "wt-val wt-err")


async def test_write_without_reply_reported(page, gw):
    dev = await open_suto(page, gw, clock=True)
    dev.only, dev.silent = {300}, True
    await page.click(BUTTON["cfg-addr"])
    await page.clock.fast_forward(4100)
    rtt, cls = await wait_write_done(page)
    assert (rtt, cls) == ("нет ответа", "wt-val wt-err")
    assert await text_of(page, "wt-recv") == "—"


async def test_poll_error_during_write_not_taken_for_write(page, gw):
    """Ответ находит свой запрос по SID: ошибка опроса — в опрос, успех записи — в запись."""
    dev = await open_suto(page, gw)
    dev.only, dev.error = {1000}, 11
    await page.wait_for_function(text_is("poll-msg"), arg="Опрос: прибор не ответил (CV 11)")
    await page.click(BUTTON["cfg-addr"])
    rtt, cls = await wait_write_done(page)
    assert rtt.endswith(" мс") and cls == "wt-val wt-rtt", rtt
    assert dev.writes == [(300, [1210, 1, 2, 0, 1])]


async def test_second_write_while_first_pending_refused(page, gw):
    dev = await open_suto(page, gw, clock=True)
    dev.only, dev.silent = {300}, True
    await page.click(BUTTON["cfg-addr"])
    await page.click(BUTTON["cfg-vnom"])
    await page.wait_for_function(text_is("cfg-msg"), arg="Предыдущая запись ещё не завершена")
    assert sum(r["FN"] == 16 for r in dev.requests) == 1


# ── UART шлюза ───────────────────────────────────────────────────────────────

UART_BUTTON = "text=UART шлюза >> .. >> button"


async def test_uart_word_length_only_7_and_8(page, gw):
    await open_suto(page, gw)
    assert await page.eval_on_selector_all("#uart-wl option", "os => os.map(o => o.value)") == ["7", "8"]


# (класс, настройки в форме, что уходит, «Применено: …»)
UART_CASES = [
    ("граница: 1200 7N1", ("1200", "7", "0", "1"), {"BR": 1200, "WL": 0, "PAR": 0, "SB": 1}, "1200 7N1"),
    ("граница: 115200 8E2", ("115200", "8", "2", "2"), {"BR": 115200, "WL": 1, "PAR": 2, "SB": 2}, "115200 8E2"),
    ("внутри: 9600 8O1", ("9600", "8", "1", "1"), {"BR": 9600, "WL": 1, "PAR": 1, "SB": 1}, "9600 8O1"),
]


async def test_uart_config_by_class_applied(page, gw):
    dev = await open_suto(page, gw)
    for kind, (br, wl, par, sb), sent, shown in UART_CASES:
        await page.select_option("#uart-baud", br)
        await page.select_option("#uart-wl", wl)
        await page.select_option("#uart-par", par)
        await page.select_option("#uart-sb", sb)
        await page.click(UART_BUTTON)
        await page.wait_for_function(text_is("uart-msg"), arg=f"Применено: {shown}")
        assert dev.configs[-1] == sent, kind


# (класс, ответ шлюза, сообщение) — просили 115200 8N1 (форма по умолчанию)
UART_ANSWERS = [
    ("применено другое", {"BR": 9600, "WL": 0, "PAR": 2, "SB": 2},
     "Применено не то, что просили: 9600 7E2 вместо 115200 8N1"),
    ("другой тип в ответе", {"BR": "x", "WL": 5, "PAR": None, "SB": {}},
     "Применено не то, что просили: ? ??? вместо 115200 8N1"),
    ("ответ без полей", {}, "Применено не то, что просили: ? ??? вместо 115200 8N1"),
    ("SB 1.5", {"BR": 115200, "WL": 1, "PAR": 0, "SB": 3},
     "Применено не то, что просили: 115200 8N1.5 вместо 115200 8N1"),
]


@pytest.mark.parametrize("kind, answer, text", UART_ANSWERS, ids=[c[0] for c in UART_ANSWERS])
async def test_uart_config_answer_shown(page, gw, kind, answer, text):
    await open_suto(page, gw)

    async def config(gw_, req):
        await req.respond(answer)
    gw.route("uart2.config", config)
    await page.click(UART_BUTTON)
    await page.wait_for_function(text_is("uart-msg"), arg=text)


async def test_uart_config_refused_reported(page, gw):
    await open_suto(page, gw)

    async def config(gw_, req):
        await req.status(protocol.STA_NO_HANDLER)
    gw.route("uart2.config", config)
    await page.click(UART_BUTTON)
    await page.wait_for_function(text_is("uart-msg"),
                                 arg="UART не настроен: шлюз отказал: нет обработчика (0x8000000E)")


async def test_uart_config_goes_to_selected_port(page, gw):
    await open_suto(page, gw)
    dev1 = ModbusRegs(gw, port=1)
    await page.select_option("#uart-sel", "uart1.modbus")
    await page.click(UART_BUTTON)
    await page.wait_for_function(text_is("uart-msg"), arg="Применено: 115200 8N1")
    assert dev1.configs == [{"BR": 115200, "WL": 1, "PAR": 0, "SB": 1}]


# ── фаззинг ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seed", range(4))
async def test_fuzz_no_garbage_on_screen(page, gw, seed):
    FuzzGateway(gw, seed=seed, noise=0.3, delay_max=0.05).install()
    await page.clock.install()
    await page.goto(gw.url("suto_s111.html"))
    await page.wait_for_function(text_is("ws-status"), arg="Подключено")
    for _ in range(20):
        await page.clock.fast_forward(600)
        await page.wait_for_timeout(30)
    await page.click(BUTTON["cfg-addr"])
    await page.click(UART_BUTTON)
    for _ in range(10):
        await page.clock.fast_forward(600)
        await page.wait_for_timeout(30)
    body = await page.evaluate(
        "[...document.querySelectorAll('.col-val, .info-bar b, #poll-msg, #cfg-msg, #uart-msg, .wt-val')]"
        ".map(e => e.id + ': ' + e.textContent)")
    assert not any(g in t for t in body for g in GARBAGE), body

    ModbusRegs(gw, at(1000, f32(7.0)))                      # шум кончился — честные ответы
    for _ in range(10):
        await page.clock.fast_forward(600)
        await page.wait_for_timeout(60)
        if await text_of(page, "val-1000") == "7.000":
            break
    assert await text_of(page, "val-1000") == "7.000"
