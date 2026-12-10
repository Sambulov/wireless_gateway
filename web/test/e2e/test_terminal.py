"""Терминал (main/flash_data/terminal) в Chrome против шлюза-посредника.

Тест играет роль прибора: принимает кадры страницы через gw.expect() и отвечает
так, как отвечает прошивка (apih_uart.c, api_core.c): ответ вызову — с SID,
рассылка (кадр приёма, смена настроек) — без SID. Страницу видим только через
DOM: экран — .xterm-rows, счётчик — #packet-count, состояние — подвал. Время
страницы — часы Playwright: паузы терминала (3 с окна «своего» ответа, 20 с
признака жизни) наяву не ждём.
"""
import base64
import pathlib

import pytest

from gw import protocol

FLASH = pathlib.Path(__file__).resolve().parents[3] / "main" / "flash_data"

DEVICE_CNF = {"BR": 115200, "WL": 1, "PAR": 0, "SB": 1, "MODE": 0, "IDLE_CH": 4}
SELECTS = ["port-sel", "mode-sel", "baud-sel", "bits-sel", "par-sel", "stop-sel"]
BUTTON_IS = "document.getElementById('connect-btn').textContent === '{}'"


def b64(s):
    return base64.b64encode(s.encode()).decode()


async def open_terminal(page, url, clock=False):
    if clock:
        await page.clock.install()
    await page.goto(url)
    await page.wait_for_selector(".xterm-rows")


async def connect(page, gw, port=2, cnf=DEVICE_CNF):
    """Кнопка «Подключиться» и ответы прибора, как у прошивки. → (apply, rx, sub)

    apply (настройки)  → ответ состоянием; изменилось — ещё и рассылка без SID
                         (вызов-применение в этот момент сам активен)
    rx {RDL}           → EXECUTING: подписка на приём жива
    sub config {RDL}   → ARG без ключей настроек — для прошивки это «применить
                         ничего»: ответ состоянием, вызов завершён, НЕ подписка
    """
    await page.click("#connect-btn")
    apply = await gw.expect(f"uart{port}.config", match=lambda r: "BR" in (r.arg or {}))
    rx = await gw.expect(f"uart{port}.rx")
    sub = await gw.expect(f"uart{port}.config")
    await apply.respond(cnf)
    if cnf["BR"] != apply.arg["BR"]:
        await gw.push(f"uart{port}.config", cnf)
    await rx.status(protocol.STA_EXECUTING)
    await sub.respond(cnf)
    await page.wait_for_function(BUTTON_IS.format("Отключиться"))
    return apply, rx, sub


async def screen(page):
    text = await page.inner_text(".xterm-rows")
    return "\n".join(l.rstrip() for l in text.replace("\xa0", " ").split("\n")).strip()


async def wait_screen(page, text):
    await page.wait_for_function(
        "t => document.querySelector('.xterm-rows').textContent.replace(/\\u00a0/g, ' ').includes(t)", arg=text)


async def status(page):
    return await page.text_content("#status-text")


# ── адрес шлюза ──────────────────────────────────────────────────────────────

async def ws_url_of(page, url):
    """Куда страница открывает WebSocket (соединение перехватывается)."""
    seen = []
    await page.route_web_socket("**", lambda ws: seen.append(ws.url))
    await open_terminal(page, url)
    await page.click("#connect-btn")
    for _ in range(100):
        if seen:
            break
        await page.wait_for_timeout(20)
    return seen[0] if seen else None


async def test_gw_param_same_host_used(page, gw):
    assert await ws_url_of(page, gw.url("terminal/")) == gw.ws_url


async def test_without_gw_param_device_port_81(page, gw):
    plain = f"http://{gw.host}:{gw.port}/terminal/"
    assert await ws_url_of(page, plain) == f"ws://{gw.host}:81/api"


async def test_foreign_gw_param_ignored(page, gw):
    # ссылка с чужим шлюзом не должна уводить набранное на чужой сервер
    evil = f"http://{gw.host}:{gw.port}/terminal/?gw=ws://evil.example:1/api"
    assert await ws_url_of(page, evil) == f"ws://{gw.host}:81/api"


async def test_page_on_8080_goes_to_8081(page):
    from gw import TestGateway
    try:
        g = await TestGateway(FLASH, port=8080).start()
    except OSError:
        pytest.skip("порт 8080 занят")
    try:
        assert await ws_url_of(page, "http://127.0.0.1:8080/terminal/") == "ws://127.0.0.1:8081/api"
    finally:
        await g.stop()


# ── подключение ──────────────────────────────────────────────────────────────

async def test_connect_applies_ui_settings_then_subscribes(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    apply, rx, sub = await connect(page, gw)

    # 115200 8N1 дуплекс — умолчание без сохранённых настроек; WL — числом бит
    assert apply.arg == {"BR": 115200, "WL": 8, "PAR": 0, "SB": 1, "MODE": 0}
    assert rx.arg == {"RDL": 200}
    assert await status(page) == "подключено"
    for sel in SELECTS:
        assert await page.is_disabled(f"#{sel}"), f"{sel} не заблокирован в сеансе"
    assert await page.text_content("#cfg-state") == "115200 бод, 8N1, дуплекс"


@pytest.mark.xfail(strict=True, reason="подписка на настройки уходит с ARG {RDL:2000}, а для "
                   "прошивки подписка — кадр БЕЗ ARG: на приборе чужая смена не видна")
async def test_subscribes_to_config_changes(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    _, _, sub = await connect(page, gw)
    assert not sub.has_arg


async def test_uart0_selected_uses_uart0_fids(page, gw):
    # регрессия: `parseInt(...) || 2` превращал uart0 (ноль) в uart2
    await open_terminal(page, gw.url("terminal/"))
    await page.select_option("#port-sel", "0")
    await connect(page, gw, port=0)
    assert await page.text_content("#channel-name") == "uart0"


async def test_settings_survive_reload(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await page.select_option("#port-sel", "1")
    await page.select_option("#baud-sel", "9600")
    await page.select_option("#par-sel", "2")
    await connect(page, gw, port=1, cnf={**DEVICE_CNF, "BR": 9600, "PAR": 2})

    await page.reload()
    await page.wait_for_selector(".xterm-rows")
    assert await page.input_value("#port-sel") == "1"
    assert await page.input_value("#baud-sel") == "9600"
    assert await page.input_value("#par-sel") == "2"


async def test_user_disconnect_unsubscribes(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    _, rx, sub = await connect(page, gw)
    await page.click("#connect-btn")

    un_rx = await gw.expect("uart2.rx")
    un_sub = await gw.expect("uart2.config")
    assert (un_rx.sid, un_rx.has_arg) == (rx.sid, False)
    assert (un_sub.sid, un_sub.has_arg) == (sub.sid, False)
    assert await status(page) == "отключено пользователем"
    assert await page.text_content("#connect-btn") == "Подключиться"
    for sel in SELECTS:
        assert not await page.is_disabled(f"#{sel}")


# ── приём ────────────────────────────────────────────────────────────────────

async def test_rx_written_to_screen_without_separators(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await connect(page, gw)
    # '#' — конец передачи на линии, '~' — потеря; на экран они не попадают
    await gw.push("uart2.rx", {"RX": b64("hel") + "#" + b64("lo") + "~" + b64(" world")})
    await wait_screen(page, "hello world")
    assert "#" not in await screen(page) and "~" not in await screen(page)


async def test_packet_counter_counts_frames(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await connect(page, gw)
    before = int(await page.text_content("#packet-count"))
    await gw.push("uart2.rx", {"RX": b64("x")})
    await page.wait_for_function(f"+document.getElementById('packet-count').textContent === {before + 1}")


async def test_rx_before_subscription_confirmed_ignored(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await page.click("#connect-btn")
    rx = await gw.expect("uart2.rx")
    await gw.push("uart2.rx", {"RX": b64("early")})          # EXECUTING ещё не было
    await rx.status(protocol.STA_EXECUTING)
    await gw.push("uart2.rx", {"RX": b64("late")})
    await wait_screen(page, "late")
    assert "early" not in await screen(page)


# ── передача ─────────────────────────────────────────────────────────────────

async def test_typed_text_sent_with_ack_and_resend(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await connect(page, gw)
    await page.click("#terminal")

    await page.keyboard.type("a")
    tx1 = await gw.expect("uart2.tx")
    assert tx1.arg == b64("a")

    await page.keyboard.type("b")                   # пока «a» не подтверждена — ждём
    await gw.expect_none("uart2.tx", within=0.3)

    await tx1.respond({"written": 0})               # порт не принял — ничего не теряем
    tx2 = await gw.expect("uart2.tx")
    assert tx2.arg == b64("ab")

    await tx2.respond({"written": 1, "left": 1, "offer": 2})   # принят только один байт
    tx3 = await gw.expect("uart2.tx")
    assert tx3.arg == b64("b")
    await tx3.respond({"written": 1, "left": 0, "offer": 1})
    await gw.expect_none("uart2.tx", within=0.3)


async def test_local_echo_shows_typed_text(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await connect(page, gw)
    await page.click("#terminal")
    await page.keyboard.type("hi")
    await wait_screen(page, "hi")
    assert await page.text_content("#echo-btn") == "Эхо: вкл"


async def test_echo_off_survives_reload(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await page.click("#echo-btn")
    await page.reload()
    await page.wait_for_selector(".xterm-rows")
    assert await page.text_content("#echo-btn") == "Эхо: выкл"


# ── настройки порта ──────────────────────────────────────────────────────────

async def test_device_correction_of_own_apply_keeps_session(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    # прибор поправил наше применение: ответ + рассылка без SID в первые 3 с —
    # это не чужое вмешательство
    await connect(page, gw, cnf={**DEVICE_CNF, "BR": 57600})
    assert await status(page) == "подключено"
    assert await page.text_content("#cfg-state") == "57600 бод, 8N1, дуплекс"


async def test_foreign_config_change_ends_session(page, gw):
    """Реакция страницы на рассылку о смене настроек. На приборе сейчас эта
    рассылка до терминала не доходит (см. test_subscribes_to_config_changes),
    здесь она подаётся напрямую."""
    await open_terminal(page, gw.url("terminal/"), clock=True)
    _, rx, sub = await connect(page, gw)
    await page.clock.fast_forward(3500)             # окно «своего» ответа прошло

    await gw.push("uart2.config", {**DEVICE_CNF, "BR": 9600, "PAR": 2})
    await page.wait_for_function(BUTTON_IS.format("Подключиться"))

    assert await status(page) == "настройки порта изменены (9600 бод, 8E1, дуплекс)"
    assert await page.input_value("#baud-sel") == "9600"
    assert await page.input_value("#par-sel") == "2"
    un_rx = await gw.expect("uart2.rx")
    assert (un_rx.sid, un_rx.has_arg) == (rx.sid, False)


# ── связь ────────────────────────────────────────────────────────────────────

async def test_link_loss_reported(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await connect(page, gw)
    await gw.drop()
    await page.wait_for_function(BUTTON_IS.format("Подключиться"))
    assert await status(page) == "отключено: связь пропала (сон ПК/сеть)"


async def test_device_close_reported_with_code(page, gw):
    await open_terminal(page, gw.url("terminal/"))
    await connect(page, gw)
    await gw.close(code=1001)
    await page.wait_for_function(BUTTON_IS.format("Подключиться"))
    assert await status(page) == "отключено: закрыто прибором (код 1001)"


async def test_keepalive_asks_sys_info(page, gw):
    await open_terminal(page, gw.url("terminal/"), clock=True)
    await connect(page, gw)
    await page.clock.fast_forward(20_000)
    ka = await gw.expect("sys.info")
    assert not ka.has_arg


@pytest.mark.xfail(strict=True, reason="onclose не вызывает reconnect(): после обрыва "
                   "сеанс возвращают только события online/visibilitychange")
async def test_link_loss_reconnects_by_itself(page, gw):
    await open_terminal(page, gw.url("terminal/"), clock=True)
    await connect(page, gw)
    first = gw.connections[-1].id
    await gw.drop()
    await page.wait_for_function(BUTTON_IS.format("Подключиться"))
    await page.clock.fast_forward(1500)             # первая пауза переподключения — 1 с
    await gw.expect_connect(after=first, timeout=2)


@pytest.mark.xfail(strict=True, reason="keepAlivePending сбрасывается таймером через 5 с, "
                   "а не ответом sys.info: молчащая связь не распознаётся никогда")
async def test_silent_link_detected_by_keepalive(page, gw):
    # run_for, а не fast_forward: fast_forward срабатывает каждым таймером не
    # больше раза и путает порядок «сброс через 5 с» / «следующий такт»
    await open_terminal(page, gw.url("terminal/"), clock=True)
    await connect(page, gw)
    first = gw.connections[-1].id
    await page.clock.run_for(20_000)
    await gw.expect("sys.info")                     # не отвечаем: связь «молчит»
    await page.clock.run_for(20_000)                # следующий такт видит: ответа не было
    await page.clock.run_for(1_500)                 # пауза переподключения — 1 с
    await gw.expect_connect(after=first, timeout=2)
