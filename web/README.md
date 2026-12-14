# web — страницы прибора на ПК, без ESP

## Зачем эта директория

Веб-страницы прибора (терминал, Modbus, Innovert…) лежат в `main/flash_data`:
их правят и их же прошивают в LittleFS. Чтобы разрабатывать и проверять их без
ESP32 и без прибора на линии, здесь лежит всё, что нужно для запуска на ПК, —
и ничего из этого не прошивается:

- `gw/` — шлюз-посредник вместо ESP: отдаёт страницы из `main/flash_data` и
  отвечает на их запросы по протоколу шлюза (`{FID, SID, ARG}`). Прибора нет и
  он не моделируется: на запросы отвечает генератор фаззинга (`gw/fuzz.py`)
  или тест;
- `test/` — тесты страниц: логика в node, шлюз, страницы в Chrome.

```
тест ──пульт──► gw (WebSocket /api, статика) ◄──протокол──► страница в браузере
                 └─► FuzzGateway (gw/fuzz.py) — ответы и кадры от генератора
```

## Подготовка (один раз)

Нужны Python 3 с `aiohttp`, node (для unit-тестов) и Chrome или Chromium
(для e2e). Из корня репозитория:

```bash
python3 -m venv --system-site-packages web/.venv       # aiohttp — из системы
web/.venv/bin/pip install playwright pytest pytest-asyncio
```

Браузеры Playwright не скачиваются: тесты берут системный Chrome
(`google-chrome`/`chromium`, или `CHROME=/путь`). Нет node — unit-тесты
пропускаются, нет Chrome — e2e пропускаются.

## Посмотреть страницу в браузере

```bash
cd web
.venv/bin/python -m gw.serve
```

и открыть в браузере http://127.0.0.1:8080/ — главную: на ней все страницы
прибора со ссылками. Список главная берёт из файлов (`sys.files`), название
страницы — из её `<title>`, поэтому новая страница с `<title>` появляется на
главной сама. На ПК `sys.files` отвечает настоящим списком `main/flash_data`
(`gw/files.py`), остальное — генератор.

Остановить — Ctrl+C. Правки в `main/flash_data` видны после обновления
страницы (F5): шлюз отдаёт файлы без кэша.

Данные страница получает от генератора: на любой запрос — ответ по форме API
(поля ARG у `uartN.modbus`, `uartN.config`, `sys.files`…) со случайными
значениями, и раз в `--interval` секунд — кадр приёма без SID по каждому
`uartN.rx`, который страница вызывала (в том числе после отписки). Других
кадров без запроса `gw.serve` не шлёт: случайная рассылка настроек порта для
терминала — смена настроек другим клиентом, и он закрыл бы сеанс через 3 с;
её проверяет `test/e2e/test_fuzz_terminal.py`. Ключи:

| Ключ | По умолчанию | Что задаёт |
|---|---|---|
| `--seed N` | 0 | генератор; при том же порядке запросов — те же данные |
| `--noise X` | 0.2 | доля ответов не по форме: молчание, случайный статус и JSON, битый кадр; 0 — только по форме |
| `--interval S` | 0.5 | секунд между кадрами приёма без запроса; 0 — не слать |
| `--port P` | 8080 | порт страниц; WebSocket — на P и P+1 |
| `--host H` | 127.0.0.1 | `0.0.0.0` — открыть с другой машины |

Каждая страница находит шлюз одинаково — `main/flash_data/gateway_url.js`:
`?gw=ws://…/api`, иначе страница на 8080 → WS на 8081 (как под QEMU), иначе
порт 81 (прибор). На порту, отличном от 8080,
`gw.serve` печатает адрес страницы с `?gw=`.

## Запустить тесты

```bash
cd web
.venv/bin/python -m pytest                               # всё
.venv/bin/python -m pytest test/test_unit_js.py          # только логика в node
.venv/bin/python -m pytest test/gw                       # только шлюз и генератор
.venv/bin/python -m pytest test/e2e                      # только страницы в Chrome
FUZZ_SEEDS=50 .venv/bin/python -m pytest test/e2e/test_fuzz_terminal.py   # больше прогонов фаззинга
FUZZ_SEED=7 .venv/bin/python -m pytest test/e2e/test_fuzz_terminal.py     # повторить упавший seed
```

- `test/unit` — логика страниц в node (`node --test test/unit/*.test.js`
  напрямую тоже работает), модули берутся из `main/flash_data`;
- `test/gw` — сам шлюз и генератор;
- `test/e2e` — страницы в Chrome: `test_terminal.py` — ответы задаёт тест,
  `test_fuzz_terminal.py` — данные от генератора; `test_modbus_page.py` —
  `modbus.html` с картой `test/e2e/data/test_device.jsonc` (её отдаёт
  `gw.files`) и ответами по таблице регистров (`test/e2e/modbus_regs.py`);
  `test_suto_s111_page.py` — `suto_s111.html` на той же таблице регистров;
  `test_pages_gateway.py` — адрес шлюза у всех страниц приборов.

Повтор по seed точен, пока запросы страницы идут в том же порядке: у каждого
FID свой генератор, но его делят ответы и кадры без запроса.

Старые проверки страниц (`tests/web/`, из корня:
`web/.venv/bin/python -m pytest tests/web`) — синтаксис и FID страниц
`main/flash_data`.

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
| `view_dom.js` | адаптер | показ в DOM и xterm |
| `page.js` | сборка | xterm, WebSocket, таймеры, localStorage → `TerminalSession` |
| `index.html`, `xterm*` | — | разметка; xterm.js как есть |

Адрес шлюза (`?gw`, 8080→8081, 81) — `main/flash_data/gateway_url.js`, общий
для всех страниц; тесты — `test/unit/gateway_url.test.js`.

Протокол (`uartN.*`, N — 0, 1, 2):

- `uartN.config` + ARG настроек `{BR, WL, PAR, SB, MODE}` — применить; ответ —
  состояние порта; смена рассылается без SID активным подпискам.
- `uartN.rx` + ARG — подписка на приём (STA EXECUTING), данные — рассылкой
  `{"RX": base64}`; повтор SID без ARG — отписка.
- `uartN.tx` + ARG `"base64"` — передача; ответ `{written, left, offer}`.
- `sys.info` раз в 20 с — признак жизни.
