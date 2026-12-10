# Терминал UART шлюза

Исходники страницы `/terminal/` прибора. В `main/flash_data/terminal/` лежит
результат сборки — его не правят: `python3 web/build.py`.

## Устройство

| Файл | Слой | Что делает |
|---|---|---|
| `session.js` | логика | сеанс: подключение, подписки, приём, передача, настройки, переподключение |
| `tx_queue.js` | логика | очередь передачи с подтверждением (`written`) |
| `rx_frame.js` | логика | кадр приёма `{"RX":"<b64>#<b64>~…"}` → текст |
| `uart_settings.js` | логика | настройки порта: вид списков ↔ вид прибора, строка «8N1» |
| `gateway_url.js` | логика | куда открывать WebSocket (`?gw`, 8080→8081, 81) |
| `view_dom.js` | адаптер | показ в DOM и xterm |
| `page.js` | сборка | xterm, WebSocket, таймеры, localStorage → `TerminalSession` |
| `index.html`, `vendor/` | — | разметка; xterm.js как есть |

Логика не знает ни DOM, ни WebSocket: проверяется в node
(`web/test/unit/terminal.test.js`), страница целиком — в Chrome
(`web/test/e2e/test_terminal.py`).

## Протокол (`uartN.*`, N — 0, 1, 2)

- `uartN.config` + ARG настроек `{BR, WL, PAR, SB, MODE}` — применить; ответ —
  состояние порта; смена рассылается без SID активным подпискам.
- `uartN.rx` + ARG — подписка на приём (STA EXECUTING), данные — рассылкой
  `{"RX": base64}`; повтор SID без ARG — отписка.
- `uartN.tx` + ARG `"base64"` — передача; ответ `{written, left, offer}`.
- `sys.info` раз в 20 с — признак жизни.
