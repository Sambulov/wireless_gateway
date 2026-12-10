"""Фаззинг терминала: прибора нет — порт uart2 типа "fuzz", приём и кадры
протокола от генератора (gw/fuzz.py), подписки и рассылки — ядро шлюза.
Страница должна их пережить — без необработанных ошибок JS (фикстура page),
не потеряв сеанс и продолжая показывать приём. Битый вход страница ловит сама
и пишет в console.error — это её штатная реакция, тест её не считает ошибкой;
главная проверка — маркер на экране после фаззинга.

Падение повторяется тем же seed: FUZZ_SEEDS=N — прогнать seed 0..N-1
(по умолчанию 4), FUZZ_SEED=K — только seed K.
"""
import os

import pytest

from gw.fuzz import Fuzz
from gw.sim import DeviceSim

STEPS = 40
PORT = 2

if "FUZZ_SEED" in os.environ:
    SEEDS = [int(os.environ["FUZZ_SEED"])]
else:
    SEEDS = list(range(int(os.environ.get("FUZZ_SEEDS", "4"))))

BUTTON_IS = "document.getElementById('connect-btn').textContent === '{}'"
SCREEN_HAS = ("t => document.querySelector('.xterm-rows').textContent"
              ".replace(/\\u00a0/g, ' ').includes(t)")
# CAN обрывает недописанную escape-последовательность, ESC c — полный сброс
# терминала (кодировка символов, режимы): иначе после случайных байтов маркер
# может не отобразиться при исправной странице.
TERMINAL_RESET = b"\x18\x1bc"
APPLY_WINDOW_MS = 3000          # session.js: кадр настроек в это окно — «свой»
TERMINAL_KEYS = ("BR", "WL", "PAR", "SB", "MODE")     # IDLE_CH терминал не задаёт


async def connected_terminal(page, gw, seed=0, clock=False):
    sim = DeviceSim(gw, uart2="fuzz", fuzz_seed=seed).install()
    if clock:
        await page.clock.install()
    await page.goto(gw.url("terminal/"))
    await page.wait_for_selector(".xterm-rows")
    await page.click("#connect-btn")
    await page.wait_for_function(BUTTON_IS.format("Отключиться"))
    return sim


async def assert_still_receiving(page, sim, seed):
    marker = f"МАРКЕР-{seed}"
    await sim.uart_rx(PORT, TERMINAL_RESET + marker.encode())
    await page.wait_for_function(SCREEN_HAS, arg=marker, timeout=5000)
    assert await page.text_content("#status-text") == "подключено"


@pytest.mark.parametrize("seed", SEEDS)
async def test_terminal_survives_fuzzed_rx(page, gw, seed):
    sim = await connected_terminal(page, gw, seed)
    fz = Fuzz(seed)

    async def transfer():
        await sim.fuzz_rx(PORT)

    async def raw():
        await sim.uart_rx_raw(PORT, fz.rx_text())

    async def split_text():
        for data, boundary in fz.split_utf8("ёжик 😀 ок"):
            await sim.uart_rx(PORT, data, boundary)

    async def frame():
        await gw.push_raw(fz.api_frame(fids=[f"uart{PORT}.rx", "uart0.rx", "sys.info"]))

    for _ in range(STEPS):
        await fz.pick([(4, lambda: transfer()), (2, lambda: raw()),
                       (1, lambda: split_text()), (2, lambda: frame())])
    await assert_still_receiving(page, sim, seed)


@pytest.mark.parametrize("seed", SEEDS)
async def test_terminal_split_utf8_shown_whole(page, gw, seed):
    sim = await connected_terminal(page, gw)
    text = "Приём ёжик ок"
    for data, boundary in Fuzz(seed).split_utf8(text):
        await sim.uart_rx(PORT, data, boundary)
    await page.wait_for_function(SCREEN_HAS, arg=text, timeout=5000)


@pytest.mark.parametrize("seed", SEEDS)
async def test_terminal_foreign_config_fuzz(page, gw, seed):
    """Чужая смена настроек терминала — сеанс закрывается с сообщением.
    Сеанс живёт, если смены не было (недопустимое прошивка не применяет, PAR и
    SB обрезает до двух бит) или сменился только IDLE_CH — его терминал не задаёт."""
    sim = await connected_terminal(page, gw, seed, clock=True)
    await page.clock.fast_forward(APPLY_WINDOW_MS + 500)
    fz = Fuzz(seed)
    for _ in range(STEPS):
        before = [sim.ports[PORT].cnf[k] for k in TERMINAL_KEYS]
        await sim.foreign_config(PORT, fz.uart_config())
        if [sim.ports[PORT].cnf[k] for k in TERMINAL_KEYS] != before:
            await page.wait_for_function(BUTTON_IS.format("Подключиться"))
            status = await page.text_content("#status-text")
            assert status.startswith("настройки порта изменены"), status
            return
    await assert_still_receiving(page, sim, seed)


@pytest.mark.xfail(strict=True, reason="в окно 3 с после своего применения любой кадр "
                   "настроек считается своим: надо признать своим ответ с cfgSid, а "
                   "отличающуюся рассылку без SID после него — чужой")
async def test_foreign_config_right_after_connect_detected(page, gw):
    sim = await connected_terminal(page, gw)
    await sim.foreign_config(PORT, {"BR": 9600})
    await page.wait_for_function(BUTTON_IS.format("Подключиться"), timeout=2000)
