# Веб-страницы прибора без ESP

Страницы (`main/flash_data`) разрабатываются и тестируются отдельно от прошивки:
веб-сервер отдаёт статику, JS работает в браузере (или в node), а на месте
прибора стоит **шлюз-посредник** `gw/` — он говорит на протоколе шлюза
(`{FID, SID, ARG}`), а тесту даёт пульт.

```
тест ──пульт──► gw (WebSocket /api, статика) ◄──протокол──► страница в Chrome
```

## Окружение (один раз)

```bash
python3 -m venv --system-site-packages web/.venv       # aiohttp — из системы
web/.venv/bin/pip install playwright pytest pytest-asyncio
```

Браузеры Playwright не скачиваются: тесты берут системный Chrome
(`google-chrome`/`chromium`, или `CHROME=/путь`).

## Ручная разработка страниц

```bash
cd web && .venv/bin/python -m gw.serve        # → http://127.0.0.1:8080/terminal/
```

uart0 — петля (что отправил, то и пришло), uart1 — СУТО S111, uart2 — Innovert
(симуляторы из `devices/`, форматы сверены с прошивкой — см. `gw/sim.py`).
Неизвестные FID получают NO_HANDLER, как от прибора. Ключи: `--uart2 loop`, `--latency-ms 200`,
`--drop 0.1`, `--host 0.0.0.0`.

Фаззинг вместо прибора: `--uart2 fuzz [--fuzz-seed 3] [--fuzz-interval 0.5]` —
прибора на порту нет, ответы Modbus и приём идут от генератора `gw/fuzz.py`,
подписки и рассылки — как у прошивки. Тот же seed — та же последовательность.

Страница находит шлюз так: `?gw=ws://…/api`, иначе страница на 8080 → WS на
8081 (как под QEMU), иначе порт 81 (прибор).

## Тесты

```bash
cd web && .venv/bin/python -m pytest          # test/gw — сам шлюз, test/e2e — страницы в Chrome
```

Пульт в тесте:

```python
await page.goto(gw.url("terminal/"))           # ?gw= уже подставлен
req = await gw.expect("uart2.config")          # что страница отправила
await req.respond({"BR": 115200})              # ответ прибора
await req.status(protocol.STA_EXECUTING)
await gw.push("uart2.rx", {"RX": "aGk="})      # рассылка прибора — без SID, как у прошивки
await gw.expect_none("uart2.tx", within=0.3)   # и чего она НЕ отправила
await gw.drop()                                # обрыв (в браузере — 1006)
gw.route("uart*", handler)                     # авто-ответы; DeviceSim(gw).install() — симуляторы
assert not gw.errors                           # исключения маршрутов (фикстуры проверяют сами)
```

Время страницы — `page.clock` (Playwright): паузы в секунды не ждём наяву.

Фаззинг в тесте (`test/e2e/test_fuzz_terminal.py`; `FUZZ_SEEDS=50` — больше
прогонов, `FUZZ_SEED=7` — повторить упавший):

```python
sim = DeviceSim(gw, uart2="fuzz", fuzz_seed=seed).install()
fz = Fuzz(seed)
await sim.fuzz_rx(2)                           # передача от генератора на приём uart2
await sim.uart_rx(2, b"bytes", "#")            # свои байты: '#' — конец передачи, '~' — потеря
await sim.uart_rx_raw(2, fz.rx_text())         # строка RX как есть, в т.ч. битая
await sim.foreign_config(2, fz.uart_config())  # настройки меняет «другой клиент»
await gw.push_raw(fz.api_frame())              # кадр протокола, в т.ч. битый JSON
sim.set_responder(1, lambda raw: b"...")       # свой ответ Modbus на кадр запроса
```
