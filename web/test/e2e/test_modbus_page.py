"""modbus.html в Chrome: карта регистров из /regmaps, опрос, показ значений, запись.

Карта — web/test/e2e/data/test_device.jsonc (по регистру на каждый способ
показа), ответы на uartN.modbus — по таблице регистров теста (modbus_regs.py).
Значение, которое страница не может показать честно (слово вне 0..65535, не
число, NaN/±∞ из float), — «?».
"""
import json

import pytest

from gw import protocol
from gw.files import SYS_BAD_ARG, SYS_OK
from gw.fuzz import FuzzGateway
from modbus_regs import MAP_NAME, MAP_TEXT, ModbusRegs, serve_map

GARBAGE = ("undefined", "NaN", "Infinity", "[object", "null")
MSG_IS = "t => document.getElementById('conn-msg').textContent.startsWith(t)"
CELL = """a => {
    const tr = [...document.querySelectorAll('#reg-body tr')].find(r => r.cells[0].textContent === String(a));
    return tr ? tr.cells[2].textContent : null;
}"""
CELL_IS = "([a, t]) => (" + CELL + ")(a) === t"


async def final_msg(page, done):
    """Дождаться итогового сообщения (done — JS-условие на текст) и вернуть его целиком:
    сравнивается точно, а не по началу строки."""
    await page.wait_for_function(f"t => ({done})(document.getElementById('conn-msg').textContent)")
    return await page.evaluate("document.getElementById('conn-msg').textContent")


AFTER_WRITE = "t => t.includes('перечитан')"     # запись закончилась перечиткой (удачной или нет)
ANY_MSG = "t => t !== ''"


async def open_modbus(page, gw, regs=None, clock=False, text=MAP_TEXT):
    """Страница с картой теста (или своей — text): карта прочитана, UART настроен, опрос идёт."""
    dev = ModbusRegs(gw, regs)
    serve_map(gw, text=text)
    if clock:
        await page.clock.install()
    await page.goto(gw.url("modbus.html"))
    await page.wait_for_function("document.getElementById('map-badge').textContent === 'Test T1'")
    await page.wait_for_function("document.getElementById('poll-badge').textContent.startsWith('опрос идёт')")
    return dev


async def cell(page, addr):
    return await page.evaluate(CELL, addr)


async def refresh(page):
    """«Обновить группу» и дождаться конца чтения."""
    await page.click("#regs-refresh")
    await page.wait_for_function(
        "document.getElementById('conn-msg').textContent !== 'Читаем группу целиком…'")


async def row_input(page, addr):
    return page.locator("#reg-body tr", has=page.locator("td.addr", has_text=f"{addr}")).first


# ── список карт (sys.files) ──────────────────────────────────────────────────

async def test_map_list_with_firmware_ok_status_loads_map(page, gw):
    # прошивка шлёт STA "0x00000000" в каждом ответе sys.files: это успех
    await open_modbus(page, gw)
    assert MAP_NAME in await page.text_content("#map-sel")


async def test_map_list_refused_reported(page, gw):
    ModbusRegs(gw)
    serve_map(gw, sta=SYS_BAD_ARG)
    await page.goto(gw.url("modbus.html"))
    await page.wait_for_function(MSG_IS, arg="Не удалось прочитать каталог /regmaps")
    assert await page.text_content("#map-sel") == "— карты не найдены —"


async def test_map_list_error_with_ok_status_reported(page, gw):
    # так отвечает apih_files.c на несуществующий путь: ERR при STA успеха
    ModbusRegs(gw)
    serve_map(gw, sta=SYS_OK, ERR="PATH")
    await page.goto(gw.url("modbus.html"))
    await page.wait_for_function(MSG_IS, arg="Не удалось прочитать каталог /regmaps")


async def test_uart_config_refused_by_core_reported(page, gw):
    ModbusRegs(gw)
    serve_map(gw)

    async def refuse(gw_, req):
        await req.status(protocol.STA_NO_HANDLER)
    gw.route("uart2.config", refuse)
    await page.goto(gw.url("modbus.html"))
    await page.wait_for_function(MSG_IS, arg="Не удалось настроить UART шлюза")


# ── подключение и опрос ──────────────────────────────────────────────────────

async def test_connect_applies_map_link_defaults(page, gw):
    dev = await open_modbus(page, gw)
    assert dev.configs[0] == {"BR": 19200, "PAR": 2, "SB": 1, "WL": 1}
    await page.wait_for_function(CELL_IS, arg=[10, "0"])
    first = dev.requests[0]
    assert (first["FN"], first["ADR"]) == (3, 7)
    assert all(rvc <= 16 for _, rvc in dev.reads)          # лимит карты на запрос


async def test_group_tab_reads_its_registers(page, gw):
    dev = await open_modbus(page, gw, {40: 77})
    await page.click("text=B — Прочее")
    await page.wait_for_function(CELL_IS, arg=[40, "77"])
    assert (40, 1) in dev.reads


# ── показ значений: классы значений по типам регистров ──────────────────────

F32_MAX = "3.4028234663852886e+38"     # toFixed от 1e21 и выше — экспонента
# (класс, регистры {адрес: значение в RD}, адрес ячейки, текст)
VALUE_CASES = [
    # u16 (первым — не ноль: ячейка до опроса уже «0»)
    ("граница", {10: 65535}, 10, "65535"),
    ("граница", {10: 0}, 10, "0"),
    ("за пределами", {10: 65536}, 10, "?"),
    ("за пределами", {10: -1}, 10, "?"),
    ("другой тип: hex-строка (по документации)", {10: "0x00ff"}, 10, "255"),
    ("другой тип: десятичная строка", {10: "12"}, 10, "12"),
    ("другой тип: мусор", {10: "abc"}, 10, "?"),
    ("другой тип: null", {10: None}, 10, "?"),
    ("другой тип: true", {10: True}, 10, "?"),
    ("другой тип: дробное", {10: 1.5}, 10, "?"),
    ("за пределами: hex-строка", {10: "0x10000"}, 10, "?"),
    ("за пределами: строка «-1»", {10: "-1"}, 10, "?"),
    ("другой тип: пустая строка", {10: ""}, 10, "?"),
    ("другой тип: объект", {10: {}}, 10, "?"),
    ("другой тип: массив", {10: [1]}, 10, "?"),
    ("внутри", {10: 1234}, 10, "1234"),
    # s16
    ("граница", {11: 0x8000}, 11, "-32768"),
    ("граница", {11: 0x7FFF}, 11, "32767"),
    ("за пределами", {11: 65536}, 11, "?"),
    ("другой тип", {11: "abc"}, 11, "?"),
    ("внутри", {11: 0xFFFE}, 11, "-2"),
    # u32 ABCD и CDAB
    ("граница", {12: 0, 13: 0}, 12, "0"),
    ("граница", {12: 0xFFFF, 13: 0xFFFF}, 12, "4294967295"),
    ("другой тип: одно из слов", {12: 1, 13: "x"}, 12, "?"),
    ("внутри", {12: 1, 13: 2}, 12, "65538"),
    ("внутри", {14: 2, 15: 1}, 14, "65538"),
    # f32
    ("граница", {16: 0x7F7F, 17: 0xFFFF}, 16, F32_MAX),
    ("за пределами: NaN", {16: 0x7FC0, 17: 0}, 16, "?"),
    ("за пределами: +∞", {16: 0x7F80, 17: 0}, 16, "?"),
    ("за пределами: −∞", {16: 0xFF80, 17: 0}, 16, "?"),
    ("другой тип: одно из слов", {16: "x", 17: 0}, 16, "?"),
    ("внутри", {16: 0x3FC0, 17: 0}, 16, "1.50"),
    # масштаб и единица
    ("граница", {18: 0}, 18, "0.0 Гц"),
    ("граница", {18: 65535}, 18, "6553.5 Гц"),
    ("за пределами", {18: 65536}, 18, "?"),
    ("другой тип", {18: None}, 18, "?"),
    ("внутри", {18: 123}, 18, "12.3 Гц"),
    # перечисление
    ("граница", {19: 0}, 19, "стоп"),
    ("за пределами словаря", {19: 7}, 19, "7"),
    ("другой тип", {19: "x"}, 19, "?"),
    ("внутри", {19: 1}, 19, "пуск"),
    # биты, BCD, строка
    ("граница", {23: 0}, 23, "Авария — нет; Ступень: 0"),
    ("внутри", {23: 0b011}, 23, "Авария — есть; Ступень: 1"),
    ("другой тип", {23: "x"}, 23, "?"),
    ("граница", {24: 0x0000}, 24, "00.00"),
    ("граница", {24: 0x9999}, 24, "99.99"),
    ("за пределами: тетрада больше 9", {24: 0x00FA}, 24, "?"),
    ("другой тип", {24: "x"}, 24, "?"),
    ("внутри", {24: 0x0102}, 24, "01.02"),
    ("граница: все 4 байта", {25: 0x4142, 26: 0x4344}, 25, "ABCD"),
    ("граница: пустая", {25: 0, 26: 0}, 25, ""),
    ("другой тип", {25: "x", 26: 0}, 25, "?"),
    ("внутри", {25: 0x4142, 26: 0}, 25, "AB"),
]


async def test_values_by_class(page, gw):
    dev = await open_modbus(page, gw)
    for kind, regs, addr, text in VALUE_CASES:
        dev.regs, dev.default = {}, 0x1111      # сначала другое значение: случай не проходит «сам»
        await refresh(page)
        assert await cell(page, addr) != text, f"{regs} ({kind}): метка совпала с ожиданием"
        dev.regs, dev.default = dict(regs), 0
        await refresh(page)
        assert await cell(page, addr) == text, f"{regs} ({kind})"


async def test_bad_word_in_alarm_shown_as_question_mark(page, gw):
    dev = await open_modbus(page, gw, {10: 3})
    await page.wait_for_function("document.getElementById('alarm_10').textContent === '3'")
    for bad in (-5, "x"):                                  # за пределами, другой тип
        dev.regs = {10: 3}
        await refresh(page)
        assert await page.text_content("#alarm_10") == "3"
        dev.regs = {10: bad}
        await refresh(page)
        assert await page.text_content("#alarm_10") == "?", bad


async def test_rd_not_array_or_short_keeps_page_alive(page, gw):
    dev = await open_modbus(page, gw, {10: 5})
    await page.wait_for_function(CELL_IS, arg=[10, "5"])
    dev.shape = lambda out: {**out, "RD": "zz"}             # RD не массив
    dev.regs = {10: 6}
    await refresh(page)
    assert await cell(page, 10) == "5"                      # старое значение, без падения
    dev.shape = lambda out: {**out, "RD": out["RD"][:1]}    # короче запроса
    await refresh(page)
    assert await cell(page, 10) == "6"


async def test_silent_device_reported(page, gw):
    dev = await open_modbus(page, gw, clock=True)
    dev.silent = True
    for _ in range(12):
        await page.clock.fast_forward(4100)
        await page.wait_for_timeout(30)
    await page.wait_for_function(MSG_IS, arg="Прибор не отвечает на запросы")


# ── запись ───────────────────────────────────────────────────────────────────

async def write(page, addr, value):
    """Записать через поле строки; сообщение сначала очищается — итог ждём новый."""
    await page.evaluate("document.getElementById('conn-msg').textContent = ''")
    row = await row_input(page, addr)
    field = row.locator("input, select").first
    if await field.evaluate("e => e.tagName") == "SELECT":
        await field.select_option(str(value))
    else:
        await field.fill(str(value))
    await row.locator("button", has_text="Записать").click()


# «Уставка»: ×0.1 Гц, в карте min 0, max 500.
# (класс, значение в поле, что уходит в регистр, «записан: …», что в ячейке после)
WRITE_CASES = [
    ("граница", "0", [0], "0 Гц", "0.0 Гц"),
    ("граница", "500", [5000], "500 Гц", "500.0 Гц"),
    ("внутри", "25.5", [255], "25.5 Гц", "25.5 Гц"),
]
# (класс, регистр, значение в поле, сообщение) — записи нет
WRITE_REFUSED = [
    ("за пределами min карты", 20, "-0.1", "Значение -0.1 вне диапазона 0…500 Гц"),
    ("за пределами max карты", 20, "500.1", "Значение 500.1 вне диапазона 0…500 Гц"),
    ("за пределами max карты (и типа после масштаба)", 20, "6553.6", "Значение 6553.6 вне диапазона 0…500 Гц"),
    ("за пределами u32", 21, "4294967296", "Значение 4294967296 вне диапазона 0…4294967295"),
    ("за пределами u32", 21, "-1", "Значение -1 вне диапазона 0…4294967295"),
]


async def test_write_scaled_u16_by_class(page, gw):
    dev = await open_modbus(page, gw)
    for kind, value, words, written, shown in WRITE_CASES:
        before, reads_before = len(dev.writes), len(dev.reads)
        await write(page, 20, value)
        assert await final_msg(page, AFTER_WRITE) == \
            f"Регистр 20 записан: {written}, перечитан: {shown}", kind
        assert dev.writes[before:] == [(20, words)], kind
        assert (20, 1) in dev.reads[reads_before:], kind     # перечитан именно он
        assert await cell(page, 20) == shown, kind


async def test_write_out_of_range_refused(page, gw):
    dev = await open_modbus(page, gw)
    for kind, addr, value, text in WRITE_REFUSED:
        await write(page, addr, value)
        assert await final_msg(page, ANY_MSG) == text, kind
        assert dev.writes == [], kind


# ── запись по типам (группа C) ───────────────────────────────────────────────

async def open_group_c(page, gw, regs=None):
    dev = await open_modbus(page, gw, regs)
    await page.click("text=C — Запись по типам")
    await page.wait_for_selector("#reg-body td.addr:text-is('75')")
    return dev


# Ожидания посчитаны независимо от страницы: слова — по IEEE 754 / дополнительному
# коду (struct.pack), тексты — как их печатает JS (toFixed по decimals карты).
# (класс, регистр, ввод, слова в регистр, «записан: …», ячейка после перечитки)
WRITE_TYPED_OK = [
    ("s16: граница", 50, "-32768", [0x8000], "-32768", "-32768"),
    ("s16: граница", 50, "32767", [0x7FFF], "32767", "32767"),
    ("s16: внутри", 50, "-5", [0xFFFB], "-5", "-5"),
    ("f32: внутри, без округления", 51, "1.5", [0x3FC0, 0], "1.5", "1.50"),
    ("f32: внутри, отрицательное", 51, "-5.5", [0xC0B0, 0], "-5.5", "-5.50"),
    ("f32: внутри, не представимо точно — назван записанный f32", 51, "0.1",
     [0x3DCC, 0xCCCD], "0.10000000149", "0.10"),
    ("f32: граница", 51, "3.4028234663852886e38", [0x7F7F, 0xFFFF],
     "3.4028234663852886e+38", "3.4028234663852886e+38"),
    ("f32: граница", 51, "-3.4028234663852886e38", [0xFF7F, 0xFFFF],
     "-3.4028234663852886e+38", "-3.4028234663852886e+38"),
    ("f32 × 0.1 + 100: внутри (raw −745)", 64, "25.5", [0xC43A, 0x4000], "25.5", "25.50"),
    ("f64: внутри", 66, "0.1", [0x3FB9, 0x9999, 0x9999, 0x999A], "0.1", "0.100"),
    ("f64: граница", 66, "1.7976931348623157e308", [0x7FEF, 0xFFFF, 0xFFFF, 0xFFFF],
     "1.7976931348623157e+308", "1.7976931348623157e+308"),
    ("s32 × −0.5 + 100: внутри", 53, "90", [0, 20], "90", "90.0"),
    ("s32 × −0.5 + 100: граница (raw −2^31)", 53, "1073741924", [0x8000, 0],
     "1073741924", "1073741924.0"),
    ("s32 × −0.5 + 100: граница (raw 2^31−1)", 53, "-1073741723.5", [0x7FFF, 0xFFFF],
     "-1073741723.5", "-1073741723.5"),
    ("u64: граница", 55, "0", [0, 0, 0, 0], "0", "0"),
    ("u64: граница точности 2^53−1", 55, "9007199254740991", [0x001F, 0xFFFF, 0xFFFF, 0xFFFF],
     "9007199254740991", "9007199254740991"),
    ("u64: внутри", 55, "70000", [0, 0, 1, 4464], "70000", "70000"),
    ("s64: граница точности −(2^53−1)", 70, "-9007199254740991", [0xFFE0, 0, 0, 1],
     "-9007199254740991", "-9007199254740991"),
    ("s64: внутри", 70, "-1", [0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF], "-1", "-1"),
    ("bcd: граница", 59, "0", [0], "0", "0000"),
    ("bcd: граница", 59, "9999", [0x9999], "9999", "9999"),
    ("bcd: внутри — десятичные цифры по тетраде", 59, "1234", [0x1234], "1234", "1234"),
    ("max_from: граница", 61, "100", [100], "100", "100"),
    ("шаг 0.3: внутри", 63, "499.8", [1666], "499.8", "499.8"),
    ("шаг 0.3: округление — назван записанный", 63, "100", [333], "99.9", "99.9"),
]
# (класс, регистр, ввод, сообщение целиком) — записи нет
WRITE_TYPED_REFUSED = [
    ("s16: за пределами", 50, "-32769", "Значение -32769 вне диапазона -32768…32767"),
    ("s16: за пределами", 50, "32768", "Значение 32768 вне диапазона -32768…32767"),
    ("s16: другой тип (пустое поле)", 50, "", "Некорректное значение"),
    ("f32: за пределами", 51, "3.5e38",
     "Значение 3.5e+38 вне диапазона -3.4028234663852886e+38…3.4028234663852886e+38"),
    ("f32: за пределами", 51, "-3.5e38",
     "Значение -3.5e+38 вне диапазона -3.4028234663852886e+38…3.4028234663852886e+38"),
    ("s32 × −0.5 + 100: за пределами", 53, "1073741924.5",
     "Значение 1073741924.5 вне диапазона -1073741723.5…1073741924"),
    ("s32 × −0.5 + 100: за пределами", 53, "-1073741724",
     "Значение -1073741724 вне диапазона -1073741723.5…1073741924"),
    ("u64: за пределами точности", 55, "9007199254740993",
     "Значение 9007199254740992 не записать точно: в регистре было бы 9007199254740992, "
     "а точно представимы целые до 2^53"),
    ("u64: максимум типа не представим в double", 55, "18446744073709551615",
     "Значение 18446744073709552000 не записать точно: в регистре было бы 18446744073709552000, "
     "а точно представимы целые до 2^53"),
    ("u64: за пределами", 55, "-1", "Значение -1 вне диапазона 0…18446744073709552000"),
    ("s64: минимум типа не представим в double", 70, "-9223372036854775808",
     "Значение -9223372036854776000 не записать точно: в регистре было бы -9223372036854776000, "
     "а точно представимы целые до 2^53"),
    ("s64: за пределами", 70, "-1e19",
     "Значение -10000000000000000000 вне диапазона -9223372036854776000…9223372036854776000"),
    ("bcd: за пределами", 59, "10000", "Значение 10000 вне диапазона 0…9999"),
    ("bcd: за пределами", 59, "-1", "Значение -1 вне диапазона 0…9999"),
    ("bcd с полями — формат ввода не совпал бы с показом", 74, "12",
     "Регистр 74: запись BCD с полями, масштабом или словарём не поддерживается"),
    ("bcd с масштабом", 75, "12.3",
     "Регистр 75: запись BCD с полями, масштабом или словарём не поддерживается"),
    ("max_from: за пределами", 61, "101", "Значение 101 вне диапазона 0…100"),
    ("шаг 0.3: округление выводит за max", 63, "500",
     "Значение 500 после округления до шага 0.3 — 500.1, вне диапазона 0…500"),
]


async def test_write_typed_by_class(page, gw):
    dev = await open_group_c(page, gw, {60: 100})
    await page.wait_for_function(CELL_IS, arg=[60, "100"])
    for kind, addr, value, words, written, shown in WRITE_TYPED_OK:
        before = len(dev.writes)
        await write(page, addr, value)
        # туда: что ушло в прибор; обратно: что перечитано и показано; и что сказано
        assert await final_msg(page, AFTER_WRITE) == \
            f"Регистр {addr} записан: {written}, перечитан: {shown}", kind
        assert dev.writes[before:] == [(addr, words)], kind
        assert await cell(page, addr) == shown, kind


async def test_write_typed_refused_by_class(page, gw):
    dev = await open_group_c(page, gw, {60: 100})
    await page.wait_for_function(CELL_IS, arg=[60, "100"])
    for kind, addr, value, text in WRITE_TYPED_REFUSED:
        await write(page, addr, value)
        assert await final_msg(page, ANY_MSG) == text, kind
        assert dev.writes == [], kind


async def test_negative_scale_and_offset_shown(page, gw):
    await open_group_c(page, gw, {53: 0, 54: 20})
    await page.wait_for_function(CELL_IS, arg=[53, "90.0"])


# (класс, регистры, адрес, текст) — показ в группе C
VALUE_CASES_C = [
    ("bcd без поля bcd: внутри", {59: 0x1234}, 59, "1234"),
    ("bcd без поля bcd: граница", {59: 0x9999}, 59, "9999"),
    ("bcd без поля bcd: тетрада больше 9", {59: 0x00FA}, 59, "?"),
    ("enum_from: внутри", {62: 1}, 62, "пуск"),
    ("enum_from: за пределами словаря", {62: 5}, 62, "5"),
    ("enum_from: другой тип", {62: "x"}, 62, "?"),
]


async def test_values_group_c_by_class(page, gw):
    dev = await open_group_c(page, gw)
    for kind, regs, addr, text in VALUE_CASES_C:
        dev.regs, dev.default = {}, 0x1111
        await refresh(page)
        assert await cell(page, addr) != text, kind
        dev.regs, dev.default = dict(regs), 0
        await refresh(page)
        assert await cell(page, addr) == text, kind


async def test_write_u32_max_accepted(page, gw):
    dev = await open_modbus(page, gw)
    await write(page, 21, "4294967295")
    assert await final_msg(page, AFTER_WRITE) == \
        "Регистр 21 записан: 4294967295, перечитан: 4294967295"
    assert dev.writes[-1] == (21, [0xFFFF, 0xFFFF])
    assert await cell(page, 21) == "4294967295"


async def test_write_not_a_number_refused(page, gw):
    dev = await open_modbus(page, gw)
    await write(page, 20, "")
    assert await final_msg(page, ANY_MSG) == "Некорректное значение"
    assert dev.writes == []


async def test_write_u32_uses_fn16_and_rereads(page, gw):
    dev = await open_modbus(page, gw)
    reads_before = len(dev.reads)
    await write(page, 21, 70000)
    assert await final_msg(page, AFTER_WRITE) == "Регистр 21 записан: 70000, перечитан: 70000"
    fn16 = [r for r in dev.requests if r["FN"] == 16][-1]
    assert (fn16["RA"], fn16["RVC"], fn16["RD"]) == (21, 2, [1, 4464])
    assert (21, 2) in dev.reads[reads_before:]
    assert await cell(page, 21) == "70000"


async def test_write_enum_from_select(page, gw):
    dev = await open_modbus(page, gw, {19: 0})
    await page.wait_for_function(CELL_IS, arg=[19, "стоп"])
    await write(page, 19, 1)
    await page.wait_for_function(CELL_IS, arg=[19, "пуск"])
    assert dev.writes[-1] == (19, [1])


async def test_write_modbus_exception_reported(page, gw):
    dev = await open_modbus(page, gw)
    dev.only = {20}
    dev.error = 2
    await write(page, 20, "1")
    assert await final_msg(page, ANY_MSG) == "Ошибка записи 20: недопустимый адрес (CV 2)"


# Кадр исключения (ERR 1 + CV) — от прибора или от драйвера шлюза; ERR без CV — отказ до линии.
@pytest.mark.parametrize("answer, why", [
    ({"ADR": 7, "FN": 6, "CV": 11, "RA": 20, "RC": 0, "ERR": 1, "RD": []},
     "прибор не ответил (CV 11)"),                          # так прошивка сообщает о молчании прибора
    ({"ERR": 1, "CV": 10}, "путь к прибору недоступен (CV 10)"),
    ({"ERR": 1, "CV": 99}, "исключение Modbus (CV 99)"),
    ({"ERR": 1, "CV": "x"}, "исключение Modbus (CV x)"),
    ({"ERR": 3}, "запрос не собран драйвером (ERR 3)"),
    ({"ERR": 4}, "нет ответа за время ожидания (ERR 4)"),
    ({"ERR": 5}, "порт занят (ERR 5)"),
    ({"ERR": 9}, "ошибка шлюза (ERR 9)"),
    ({"ERR": {}}, "ошибка шлюза (ERR ?)"),
    ({"ERR": "constructor"}, "ошибка шлюза (ERR constructor)"),     # не метод Object
    ({"ERR": 1, "CV": "toString"}, "исключение Modbus (CV toString)"),
])
async def test_write_refused_by_gateway_reported(page, gw, answer, why):
    dev = await open_modbus(page, gw)
    dev.only = {20}
    dev.answer = answer
    await write(page, 20, "1")
    assert await final_msg(page, ANY_MSG) == f"Ошибка записи 20: {why}"


async def test_write_refused_by_core_status_reported(page, gw):
    dev = await open_modbus(page, gw)
    dev.status = protocol.STA_NO_HANDLER
    await write(page, 20, "1")
    assert await final_msg(page, ANY_MSG) == "Ошибка записи 20: шлюз отказал (0x8000000E)"


async def test_failed_reread_shows_question_mark_not_guess(page, gw):
    dev = await open_modbus(page, gw, {20: 100})
    await refresh(page)
    assert await cell(page, 20) == "10.0 Гц"
    dev.only = {20}
    dev.read_answer = {"ERR": 5}
    await write(page, 20, "25.5")
    assert await final_msg(page, AFTER_WRITE) == \
        "Регистр 20 записан: 25.5 Гц, но не перечитан: порт занят (ERR 5)"
    assert dev.writes[-1] == (20, [255])
    assert await cell(page, 20) == "?"


async def test_short_reread_reason_is_no_data(page, gw):
    dev = await open_modbus(page, gw, {20: 100})
    dev.only = {20}
    dev.read_answer = {"ADR": 7, "FN": 3, "CV": 0, "RA": 20, "RC": 0, "ERR": 0, "RD": []}
    await write(page, 20, "25.5")
    assert await final_msg(page, AFTER_WRITE) == \
        "Регистр 20 записан: 25.5 Гц, но не перечитан: ответ без данных"
    assert await cell(page, 20) == "?"


async def test_write_without_reply_reported(page, gw):
    dev = await open_modbus(page, gw, clock=True)
    dev.silent = True
    await write(page, 20, "1")
    await page.wait_for_timeout(100)
    await page.clock.fast_forward(3100)
    assert await final_msg(page, ANY_MSG) == "Ошибка записи 20: нет ответа"


async def test_command_writes_its_steps(page, gw):
    dev = await open_modbus(page, gw, {19: 1})
    await page.click("#commands button:has-text('Сброс')")
    await page.wait_for_function("document.getElementById('cmd-msg').textContent === 'Команда «Сброс» выполнена'")
    assert dev.writes[-1] == (19, [0])


async def test_command_with_non_word_step_not_started(page, gw):
    dev = await open_modbus(page, gw)
    await page.click("#commands button:has-text('Не слово')")
    await page.wait_for_function(
        "document.getElementById('cmd-msg').textContent === 'Команда «Не слово» не выполнена: "
        "в карте шаг (адрес 20) со значением 70000 — не слово 0…65535'")
    assert dev.writes == []                               # и первый, верный, шаг не ушёл


# Шаги команд по классам: карта с ними подставляется из теста — часть из них
# валидатор карт не пропустил бы, а страница должна отказать сама.
# (класс, второй шаг, причина в сообщении); первый шаг верный — он не должен уйти.
COMMAND_STEPS_REFUSED = [
    ("другой тип: нет value", {"addr": 20}, "шаг (адрес 20) без значения"),
    ("другой тип: value_from", {"addr": 20, "value_from": {"addr": 19}},
     "шаг (адрес 20) с value_from — страница его не поддерживает"),
    ("другой тип: null", {"addr": 20, "value": None},
     "шаг (адрес 20) со значением null — не слово 0…65535"),
    ("другой тип: строка", {"addr": 20, "value": "5"},
     'шаг (адрес 20) со значением "5" — не слово 0…65535'),
    ("другой тип: дробное", {"addr": 20, "value": 1.5},
     "шаг (адрес 20) со значением 1.5 — не слово 0…65535"),
    ("за пределами: −1", {"addr": 20, "value": -1},
     "шаг (адрес 20) со значением -1 — не слово 0…65535"),
    ("за пределами: 65536 в списке", {"addr": 21, "value": [1, 65536]},
     "шаг (адрес 21) со значением 65536 — не слово 0…65535"),
    ("граница: пустой список", {"addr": 21, "value": []},
     "шаг (адрес 21) с пустым списком значений"),
    ("другой тип: адрес строкой", {"addr": "20", "value": 1}, 'адрес "20" — не 0…65535'),
    ("за пределами: адрес 65536", {"addr": 65536, "value": 1}, "адрес 65536 — не 0…65535"),
]
RESET_CMD = '{ "id": "reset", "name": "Сброс", "steps": [ { "write": { "addr": 19, "value": 0 } } ] }'


def map_with_command(second_step):
    cmd = {"id": "probe", "name": "Проба",
           "steps": [{"write": {"addr": 19, "value": 0}}, {"write": second_step}]}
    assert MAP_TEXT.count(RESET_CMD) == 1
    return MAP_TEXT.replace(RESET_CMD, RESET_CMD + ",\n    " + json.dumps(cmd, ensure_ascii=False))


@pytest.mark.parametrize("kind, step, why", COMMAND_STEPS_REFUSED, ids=[c[0] for c in COMMAND_STEPS_REFUSED])
async def test_command_step_by_class_not_started(page, gw, kind, step, why):
    dev = await open_modbus(page, gw, text=map_with_command(step))
    await page.click("#commands button:has-text('Проба')")
    await page.wait_for_function("document.getElementById('cmd-msg').textContent !== ''")
    assert await page.evaluate("document.getElementById('cmd-msg').textContent") == \
        f"Команда «Проба» не выполнена: в карте {why}"
    assert dev.writes == []


async def test_command_max_words_written(page, gw):
    dev = await open_modbus(page, gw, text=map_with_command({"addr": 21, "value": [65535, 0]}))
    await page.click("#commands button:has-text('Проба')")
    await page.wait_for_function("document.getElementById('cmd-msg').textContent === 'Команда «Проба» выполнена'")
    assert dev.writes == [(19, [0]), (21, [65535, 0])]


async def test_command_step_refused_reported(page, gw):
    dev = await open_modbus(page, gw)
    dev.error = 11
    await page.click("#commands button:has-text('Сброс')")
    await page.wait_for_function(
        "document.getElementById('cmd-msg').textContent === "
        "'Шаг не выполнен (адрес 19), прибор не ответил (CV 11)'")


# ── фаззинг ──────────────────────────────────────────────────────────────────

SEEDS = [0, 1, 2, 3]


@pytest.mark.parametrize("seed", SEEDS)
async def test_values_survive_fuzz(page, gw, seed):
    """Ответы на uart2.modbus — генератор (с шумом): в ячейках нет undefined/NaN/
    [object…, страница опрашивает дальше и после шума показывает правду."""
    FuzzGateway(gw, seed=seed, noise=0.3, delay_max=0.05).install()
    serve_map(gw)

    async def config(gw_, req):
        await req.respond(req.arg)
    gw.route("uart2.config", config)
    await page.clock.install()
    await page.goto(gw.url("modbus.html"))
    await page.wait_for_function("document.getElementById('poll-badge').textContent.startsWith('опрос идёт')")
    for _ in range(15):
        await page.clock.fast_forward(4100)
        await page.wait_for_timeout(60)
    texts = await page.evaluate(
        "[...document.querySelectorAll('#reg-body tr')].filter(r => r.cells[0].textContent !== '25')"
        ".map(r => r.cells[0].textContent + ': ' + r.cells[2].textContent)")
    texts.append(await page.text_content("#alarms"))
    assert not any(g in t for t in texts for g in GARBAGE), texts

    ModbusRegs(gw, {10: 4242})                               # шум кончился — честные ответы
    for _ in range(6):
        await page.clock.fast_forward(4100)
        await page.wait_for_timeout(100)
        if await cell(page, 10) == "4242":
            break
    assert await cell(page, 10) == "4242"
