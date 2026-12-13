"""Фаззинг терминала: прибора нет, на запросы страницы шлюз отвечает данными
генератора (gw/fuzz.py), сам шлёт кадры приёма и настроек. Страница должна
это пережить — без необработанных ошибок JS (фикстура page) и без мусора в
строке состояния, а пока сеанс на связи (статус «подключено» — приём
подтверждён) — показывать принятое. Битый
вход страница ловит сама и пишет в console.error — это её штатная реакция.

Падение повторяется тем же seed: FUZZ_SEEDS=N — прогнать seed 0..N-1
(по умолчанию 4), FUZZ_SEED=K — только seed K.
"""
import os

import pytest

from gw.fuzz import Fuzz, FuzzGateway

STEPS = 40
RX, CONFIG = "uart2.rx", "uart2.config"
NOISE = 0.3

if "FUZZ_SEED" in os.environ:
    SEEDS = [int(os.environ["FUZZ_SEED"])]
else:
    SEEDS = list(range(int(os.environ.get("FUZZ_SEEDS", "4"))))

BUTTON_IS = "document.getElementById('connect-btn').textContent === '{}'"
STATUS_IS = "document.getElementById('status-text').textContent === '{}'"
SCREEN_HAS = ("t => document.querySelector('.xterm-rows').textContent"
              ".replace(/\\u00a0/g, ' ').includes(t)")
# CAN обрывает недописанную escape-последовательность, ESC c — полный сброс
# терминала (кодировка символов, режимы): иначе после случайных байтов маркер
# может не отобразиться при исправной странице.
TERMINAL_RESET = b"\x18\x1bc"
APPLY_WINDOW_MS = 3000          # session.js: кадр настроек в это окно — «свой»
TERMINAL_KEYS = ("BR", "WL", "PAR", "SB", "MODE")     # UartSettings.same
GARBAGE = ("undefined", "NaN", "[object", "null")


async def connected_terminal(page, gw, seed=0, clock=False):
    """Терминал на связи; на время подключения шлюз отвечает только по форме API."""
    fz = FuzzGateway(gw, seed=seed, noise=0).install()
    if clock:
        await page.clock.install()
    await page.goto(gw.url("terminal/"))
    await page.wait_for_selector(".xterm-rows")
    await page.click("#connect-btn")
    await page.wait_for_function(STATUS_IS.format("подключено"))
    return fz


async def on_line(page):
    return (await status(page) == "подключено"
            and await page.text_content("#connect-btn") == "Отключиться")


async def status(page):
    text = await page.text_content("#status-text")
    assert not any(g in text for g in GARBAGE), text
    return text


async def assert_shows_rx_while_connected(page, fz, seed):
    if not await on_line(page):
        return                  # связь сорвана данными фаззинга — проверять приём не на чем
    fz.noise = 0
    marker = f"МАРКЕР-{seed}"
    await fz.rx(RX, TERMINAL_RESET + marker.encode())
    await page.wait_for_function(SCREEN_HAS, arg=marker, timeout=5000)


@pytest.mark.parametrize("seed", SEEDS)
async def test_terminal_survives_fuzz(page, gw, seed):
    fz = await connected_terminal(page, gw, seed)
    fz.noise = NOISE
    steps = Fuzz(seed)

    async def split_text():
        for data, boundary in steps.split_utf8("ёжик 😀 ок"):
            await fz.rx(RX, data, boundary)

    async def typing():
        await page.click(".xterm")
        await page.keyboard.type(steps.choice(["a", "AT\r", "привет", "\x7f"]))

    for _ in range(STEPS):
        await steps.pick([
            (4, lambda: fz.feed(RX)),
            (2, lambda: gw.push_raw(steps.api_frame(fids=[RX, "uart0.rx"]))),
            (1, lambda: split_text()),
            (1, lambda: typing()),
        ])
    await status(page)
    await assert_shows_rx_while_connected(page, fz, seed)


@pytest.mark.parametrize("seed", SEEDS)
async def test_terminal_split_utf8_shown_whole(page, gw, seed):
    fz = await connected_terminal(page, gw)
    text = "Приём ёжик ок"
    for data, boundary in Fuzz(seed).split_utf8(text):
        await fz.rx(RX, data, boundary)
    await page.wait_for_function(SCREEN_HAS, arg=text, timeout=5000)


def js_int(v):
    """Number.isInteger в JS после JSON: 9600.0 — целое, true — нет."""
    if isinstance(v, bool):
        return False
    return isinstance(v, int) or (isinstance(v, float) and v.is_integer())


def valid_for_terminal(cfg):
    """Как UartSettings.valid: иначе кадр — не настройки порта."""
    one_of = lambda k, n: js_int(cfg.get(k)) and 0 <= cfg[k] < n
    return (js_int(cfg.get("BR")) and cfg["BR"] > 0
            and js_int(cfg.get("WL")) and cfg["WL"] in (0, 1, 7, 8)
            and one_of("PAR", 3) and js_int(cfg.get("SB")) and cfg["SB"] in (1, 2, 3)
            and one_of("MODE", 3))


def same_for_terminal(a, b):
    """Как UartSettings.same: строгое === по ключам (true не равно 1)."""
    key = lambda cfg, k: (type(cfg[k]), cfg[k]) if k in cfg else None
    return all(key(a, k) == key(b, k) for k in TERMINAL_KEYS)


@pytest.mark.parametrize("seed", SEEDS)
async def test_terminal_config_frames_fuzz(page, gw, seed):
    """Кадр настроек после окна применения: те же настройки, что уже приняты, —
    сеанс живёт; другие — сеанс закрыт с сообщением. Кадр без BR или с полем
    не того типа / вне набора страница не считает настройками — сеанс живёт."""
    fz = await connected_terminal(page, gw, seed, clock=True)
    await page.clock.fast_forward(APPLY_WINDOW_MS + 500)
    gen = Fuzz(seed)
    accepted = None             # последний кадр, после которого сеанс остался жив
    for _ in range(STEPS):
        cfg = dict(accepted) if accepted and gen.random() < 0.3 else gen.config_arg()
        await gw.push(CONFIG, cfg)
        await page.wait_for_timeout(50)
        if "BR" not in cfg or not valid_for_terminal(cfg):
            assert await on_line(page), f"сеанс закрыт кадром не-настроек {cfg}"
            continue
        expect_stay = accepted is not None and same_for_terminal(accepted, cfg)
        if expect_stay or accepted is None:
            if await on_line(page):
                accepted = cfg
                continue
            assert not expect_stay, f"сеанс закрыт на тех же настройках {cfg}"
        await page.wait_for_function(BUTTON_IS.format("Подключиться"))
        assert (await status(page)).startswith("настройки порта изменены"), cfg
        return
    await assert_shows_rx_while_connected(page, fz, seed)


async def test_terminal_stays_connected_like_gw_serve(page, gw):
    """Кадры без запроса — только приём (как в gw.serve): окно применения
    прошло, сеанс жив."""
    await page.clock.install()
    FuzzGateway(gw, seed=0, noise=0, interval=0.05, delay_max=0,
                feeds=lambda fid: fid.endswith(".rx")).install()
    await page.goto(gw.url("terminal/"))
    await page.wait_for_selector(".xterm-rows")
    await page.click("#connect-btn")
    await page.wait_for_function(STATUS_IS.format("подключено"))
    # ответ на подписку настроек идёт после подтверждения приёма: пришедший
    # после перемотки часов страницы, он был бы вне окна применения — наяву
    # он приходит в окне, поэтому сначала дожидаемся его
    await page.wait_for_timeout(300)
    await page.clock.fast_forward(APPLY_WINDOW_MS + 1000)
    await page.wait_for_timeout(500)                # кадры приёма идут наяву
    assert await on_line(page), await page.text_content("#status-text")


@pytest.mark.xfail(strict=True, reason="в окно 3 с после своего применения любой кадр "
                   "настроек считается своим: надо признать своим ответ с cfgSid, а "
                   "отличающуюся рассылку без SID после него — чужой")
async def test_foreign_config_right_after_connect_detected(page, gw):
    await connected_terminal(page, gw)
    base = {"WL": 1, "PAR": 0, "SB": 1, "MODE": 0, "IDLE_CH": 4}
    for br in (1234, 4321):         # хотя бы один отличается от принятых страницей
        await gw.push(CONFIG, {**base, "BR": br})
    await page.wait_for_function(BUTTON_IS.format("Подключиться"), timeout=2000)
