# Веб-страницы прибора без ESP

Исходники страниц лежат в `main/flash_data` — их правят и их же прошивают;
сборки нет. В `web/` — только то, что нужно для запуска и проверки страниц на
ПК, и это не прошивается: шлюз-посредник `gw/` и тесты.

На месте прибора стоит **шлюз-посредник** `gw/`: отдаёт статику из
`main/flash_data`, говорит на протоколе шлюза (`{FID, SID, ARG}`) и даёт тесту
пульт. Прибора нет и он не моделируется: на запросы отвечает тест или фаззинг.

```
тест ──пульт──► gw (WebSocket /api, статика) ◄──протокол──► страница в Chrome
                 └─► FuzzGateway (gw/fuzz.py) — ответы и кадры от генератора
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

На любой запрос страницы отвечает генератор `gw/fuzz.py`: по форме API
(поля ARG у `uartN.modbus`, `uartN.config`, `sys.files`…), значения случайные;
доля ответов не по форме (молчание, случайный статус и JSON, битый кадр) —
`--noise` (0 — только по форме). Раз в `--interval` секунд шлюз сам шлёт кадр
без SID по каждому FID, который страница вызывала. Тот же `--seed` — те же
данные. `--host 0.0.0.0` — открыть с другой машины.

Страница находит шлюз так: `?gw=ws://…/api`, иначе страница на 8080 → WS на
8081 (как под QEMU), иначе порт 81 (прибор).

## Тесты

```bash
cd web && .venv/bin/python -m pytest
```

- `test/unit` — логика страниц в node, модули берутся из `main/flash_data`;
- `test/gw` — сам шлюз и генератор;
- `test/e2e` — страницы в Chrome.

Пульт в тесте:

```python
await page.goto(gw.url("terminal/"))           # ?gw= уже подставлен
req = await gw.expect("uart2.config")          # что страница отправила
await req.respond({"BR": 115200})              # ответ
await req.status(protocol.STA_EXECUTING)
await gw.push("uart2.rx", {"RX": "aGk="})      # кадр без SID всем соединениям
await gw.expect_none("uart2.tx", within=0.3)   # и чего она НЕ отправила
await gw.drop()                                # обрыв (в браузере — 1006)
gw.route("uart*", handler)                     # авто-ответы
assert not gw.errors                           # исключения маршрутов (фикстуры проверяют сами)
```

Время страницы — `page.clock` (Playwright): паузы в секунды не ждём наяву.

Фаззинг в тесте (`test/e2e/test_fuzz_terminal.py`; `FUZZ_SEEDS=50` — больше
прогонов, `FUZZ_SEED=7` — повторить упавший):

```python
fz = FuzzGateway(gw, seed=seed, noise=0.3).install()
await fz.feed("uart2.rx")                      # кадр от генератора
await fz.rx("uart2.rx", b"bytes", "#")         # свои байты: '#' — конец передачи, '~' — потеря
await gw.push_raw(fz.fuzz("x").api_frame())    # кадр протокола, в т.ч. битый JSON
```

## Терминал (`main/flash_data/terminal/`)

`index.html` подключает модули по порядку; в node их загружает `require`
(строка `module.exports` в конце модуля, в браузере не срабатывает).

| Файл | Слой | Что делает |
|---|---|---|
| `session.js` | логика | сеанс: подключение, подписки, приём, передача, настройки, переподключение |
| `tx_queue.js` | логика | очередь передачи с подтверждением (`written`) |
| `rx_frame.js` | логика | кадр приёма `{"RX":"<b64>#<b64>~…"}` → текст |
| `uart_settings.js` | логика | настройки порта: вид списков ↔ вид прибора, строка «8N1» |
| `gateway_url.js` | логика | куда открывать WebSocket (`?gw`, 8080→8081, 81) |
| `view_dom.js` | адаптер | показ в DOM и xterm |
| `page.js` | сборка | xterm, WebSocket, таймеры, localStorage → `TerminalSession` |
| `index.html`, `xterm*` | — | разметка; xterm.js как есть |

Протокол (`uartN.*`, N — 0, 1, 2):

- `uartN.config` + ARG настроек `{BR, WL, PAR, SB, MODE}` — применить; ответ —
  состояние порта; смена рассылается без SID активным подпискам.
- `uartN.rx` + ARG — подписка на приём (STA EXECUTING), данные — рассылкой
  `{"RX": base64}`; повтор SID без ARG — отписка.
- `uartN.tx` + ARG `"base64"` — передача; ответ `{written, left, offer}`.
- `sys.info` раз в 20 с — признак жизни.
