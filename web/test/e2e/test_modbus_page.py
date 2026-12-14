"""modbus.html в Chrome: карта регистров из /regmaps, опрос, показ значений, запись.

Карта — web/test/e2e/data/test_device.jsonc (по регистру на каждый способ
показа), ответы на uartN.modbus — по таблице регистров теста (modbus_regs.py).
Значение, которое страница не может показать честно (слово вне 0..65535, не
число, NaN/±∞ из float), — «?».
"""
import pytest

from gw.files import SYS_BAD_ARG
from gw.fuzz import FuzzGateway
from modbus_regs import MAP_NAME, ModbusRegs, serve_map

GARBAGE = ("undefined", "NaN", "Infinity", "[object", "null")
MSG_IS = "t => document.getElementById('conn-msg').textContent.startsWith(t)"
CELL = """a => {
    const tr = [...document.querySelectorAll('#reg-body tr')].find(r => r.cells[0].textContent === String(a));
    return tr ? tr.cells[2].textContent : null;
}"""
CELL_IS = "([a, t]) => (" + CELL + ")(a) === t"


async def open_modbus(page, gw, regs=None, clock=False):
    """Страница с картой теста: карта прочитана, UART настроен, опрос идёт."""
    dev = ModbusRegs(gw, regs)
    serve_map(gw)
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
    # u16
    ("граница", {10: 0}, 10, "0"),
    ("граница", {10: 65535}, 10, "65535"),
    ("за пределами", {10: 65536}, 10, "?"),
    ("за пределами", {10: -1}, 10, "?"),
    ("другой тип: hex-строка (по документации)", {10: "0x00ff"}, 10, "255"),
    ("другой тип: десятичная строка", {10: "12"}, 10, "12"),
    ("другой тип: мусор", {10: "abc"}, 10, "?"),
    ("другой тип: null", {10: None}, 10, "?"),
    ("другой тип: true", {10: True}, 10, "?"),
    ("другой тип: дробное", {10: 1.5}, 10, "?"),
    ("внутри", {10: 1234}, 10, "1234"),
    # s16
    ("граница", {11: 0x8000}, 11, "-32768"),
    ("граница", {11: 0x7FFF}, 11, "32767"),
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
    ("внутри", {16: 0x3FC0, 17: 0}, 16, "1.50"),
    # масштаб и единица
    ("граница", {18: 0}, 18, "0.0 Гц"),
    ("граница", {18: 65535}, 18, "6553.5 Гц"),
    ("внутри", {18: 123}, 18, "12.3 Гц"),
    # перечисление
    ("граница", {19: 0}, 19, "стоп"),
    ("за пределами словаря", {19: 7}, 19, "7"),
    ("внутри", {19: 1}, 19, "пуск"),
    # биты, BCD, строка
    ("граница", {23: 0}, 23, "Авария — нет; Ступень: 0"),
    ("внутри", {23: 0b011}, 23, "Авария — есть; Ступень: 1"),
    ("другой тип", {23: "x"}, 23, "?"),
    ("внутри", {24: 0x0102}, 24, "01.02"),
    ("внутри", {25: 0x4142, 26: 0}, 25, "AB"),
]


async def test_values_by_class(page, gw):
    dev = await open_modbus(page, gw)
    for kind, regs, addr, text in VALUE_CASES:
        dev.regs = dict(regs)
        await refresh(page)
        assert await cell(page, addr) == text, f"{regs} ({kind})"


async def test_bad_word_in_alarm_shown_as_question_mark(page, gw):
    dev = await open_modbus(page, gw, {10: 3})
    await page.wait_for_function("document.getElementById('alarm_10').textContent === '3'")
    dev.regs = {10: -5}
    await refresh(page)
    assert await page.text_content("#alarm_10") == "?"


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
    row = await row_input(page, addr)
    field = row.locator("input, select").first
    if await field.evaluate("e => e.tagName") == "SELECT":
        await field.select_option(str(value))
    else:
        await field.fill(str(value))
    await row.locator("button", has_text="Записать").click()


# (класс, значение в поле «Уставка» (×0.1 Гц), что уходит в регистр, что в ячейке после)
WRITE_CASES = [
    ("граница", "0", [0], "0.0 Гц"),
    ("граница", "6553.5", [65535], "6553.5 Гц"),
    ("внутри", "25.5", [255], "25.5 Гц"),
]


async def test_write_scaled_u16_by_class(page, gw):
    dev = await open_modbus(page, gw)
    for kind, value, words, shown in WRITE_CASES:
        before = len(dev.writes)
        await page.evaluate("document.getElementById('conn-msg').textContent = ''")
        await write(page, 20, value)
        await page.wait_for_function(MSG_IS, arg="Регистр 20 записан и перечитан")   # после записи — перечитан
        assert dev.writes[before:] == [(20, words)], kind
        assert dev.reads[-1] == (20, 1), kind                # перечитан именно он
        assert await cell(page, 20) == shown, kind


async def test_write_not_a_number_refused(page, gw):
    dev = await open_modbus(page, gw)
    row = await row_input(page, 20)
    await row.locator("input").fill("")
    await row.locator("button", has_text="Записать").click()
    await page.wait_for_function(MSG_IS, arg="Некорректное значение")
    assert dev.writes == []


async def test_write_u32_uses_fn16(page, gw):
    dev = await open_modbus(page, gw)
    await write(page, 21, 70000)
    await page.wait_for_function(MSG_IS, arg="Регистр 21 записан")
    fn16 = [r for r in dev.requests if r["FN"] == 16][-1]
    assert (fn16["RA"], fn16["RVC"], fn16["RD"]) == (21, 2, [1, 4464])


async def test_write_enum_from_select(page, gw):
    dev = await open_modbus(page, gw, {19: 0})
    await page.wait_for_function(CELL_IS, arg=[19, "стоп"])
    await write(page, 19, 1)
    await page.wait_for_function(CELL_IS, arg=[19, "пуск"])
    assert dev.writes[-1] == (19, [1])


async def test_write_modbus_exception_reported(page, gw):
    dev = await open_modbus(page, gw)
    dev.error = 2
    await write(page, 20, "1")
    await page.wait_for_function(MSG_IS, arg="Ошибка записи 20: код 2 (1)")


async def test_write_without_reply_reported(page, gw):
    dev = await open_modbus(page, gw, clock=True)
    dev.silent = True
    await write(page, 20, "1")
    await page.wait_for_timeout(100)
    await page.clock.fast_forward(3100)
    await page.wait_for_function(MSG_IS, arg="Ошибка записи 20: нет ответа")


async def test_command_writes_its_steps(page, gw):
    dev = await open_modbus(page, gw, {19: 1})
    await page.click("#commands button:has-text('Сброс')")
    await page.wait_for_function("document.getElementById('cmd-msg').textContent === 'Команда «Сброс» выполнена'")
    assert dev.writes[-1] == (19, [0])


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
