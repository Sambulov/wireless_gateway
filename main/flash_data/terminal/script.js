/* СОБРАНО web/build.py из web/src/terminal/ — не править здесь: правка
 * пропадёт при следующей сборке. Модули: gateway_url.js, uart_settings.js, rx_frame.js, tx_queue.js, session.js, view_dom.js, page.js. */

/* ── gateway_url.js ── */
/* Куда странице открывать WebSocket.
 *
 * ?gw=ws://… — шлюз задан явно (страница на поддельном шлюзе, web/gw).
 * Принимается только тот же хост, что у страницы, или loopback: иначе ссылка
 * http://<прибор>/terminal/?gw=ws://чужой/… уводила бы всё набранное на чужой
 * сервер. Без ?gw: страница на 8080 → WebSocket на 8081 (под QEMU так
 * проброшено), иначе порт 81 (прибор, CONFIG_WEB_SOCKET_SERVER_PORT).
 *
 * loc — {hostname, port, search}, как у window.location. */
function gatewayUrl(loc) {
    const wsPort = (loc.port === '8080') ? 8081 : 81;
    const fallback = `ws://${loc.hostname}:${wsPort}/api`;
    const gw = new URLSearchParams(loc.search).get('gw');
    if (!gw) return fallback;
    try {
        const u = new URL(gw);
        const local = ['127.0.0.1', 'localhost', '[::1]'];
        if ((u.protocol === 'ws:' || u.protocol === 'wss:')
            && (u.hostname === loc.hostname || local.includes(u.hostname)))
            return gw;
    } catch (e) { /* не адрес — остаёмся на приборе */ }
    return fallback;
}


/* ── uart_settings.js ── */
/* Настройки порта: вид списков страницы ↔ вид прибора (apih_uart.c).
 *
 * Биты данных прибор отдаёт кодом перечисления (1 — восемь, 0 — семь), а в
 * списке стоят сами биты (8 и 7). Без приведения «свои» настройки не совпадали
 * бы с ответом, и страница принимала бы собственное применение за чужое
 * вмешательство. Прибор принимает оба вида. */
const UartSettings = (() => {
    const is8 = wl => wl === 8 || wl === 1;

    /* Как присылает прибор: WL — кодом */
    function asDevice(cfg) {
        return { BR: cfg.BR, PAR: cfg.PAR, SB: cfg.SB, MODE: cfg.MODE, WL: is8(cfg.WL) ? 1 : 0 };
    }

    /* Как стоит в списках: WL — числом бит */
    function asUi(cfg) {
        return { BR: cfg.BR, PAR: cfg.PAR, SB: cfg.SB, MODE: cfg.MODE, WL: is8(cfg.WL) ? 8 : 7 };
    }

    /* Те же настройки порта (оба — в виде прибора) */
    function same(a, b) {
        return !!a && !!b && a.BR === b.BR && a.WL === b.WL && a.PAR === b.PAR
            && a.SB === b.SB && a.MODE === b.MODE;
    }

    /* Строка, как принято у последовательных портов: «115200 бод, 8N1, дуплекс» */
    function format(cfg) {
        const bits = is8(cfg.WL) ? 8 : 7;
        const par = ['N', 'O', 'E'][cfg.PAR] || '?';
        const stop = (cfg.SB === 3) ? '1.5' : String(cfg.SB);
        /* Режимы: 0 — дуплекс, 1 — полудуплекс, 2 — однопроводный. */
        const mode = ['дуплекс', 'полудуплекс', 'однопроводный'][cfg.MODE] || 'дуплекс';
        return `${cfg.BR} бод, ${bits}${par}${stop}, ${mode}`;
    }

    return { asDevice, asUi, same, format };
})();


/* ── rx_frame.js ── */
/* Кадр приёма uartN.rx: {"RX":"<base64>[<спецсимвол><base64>]…"}.
 *
 * В данных два спецсимвола, которых не бывает в base64:
 *   '#' — передача на линии закончилась (idle), кадр закрыт;
 *   '~' — здесь потеряли часть данных.
 * Кусок без разделителя — продолжение предыдущего: длинный кадр приходит
 * частями. Терминалу деление не нужно, он пишет байты подряд, поэтому
 * спецсимволы из потока выбрасываются. Принимается и старая форма — голая
 * строка base64. */
const RxFrame = (() => {
    /* ARG кадра → куски base64 без разделителей */
    function chunks(arg) {
        const raw = (typeof arg === 'string') ? arg : ((arg && arg.RX) || '');
        return raw.split(/[#~]/).filter(s => s.length > 0);
    }

    function bytesOf(b64) {
        const bin = atob(b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        return bytes;
    }

    /* Кусок base64 → текст (UTF-8). Битый base64 — исключение. */
    function decode(b64) {
        return new TextDecoder().decode(bytesOf(b64));
    }

    /* Декодер потока: символ UTF-8, разрезанный между кадрами, собирается из
     * кусков, а не превращается в два «�». Один на сеанс. */
    function decoder() {
        const td = new TextDecoder();
        return { decode: (b64) => td.decode(bytesOf(b64), { stream: true }) };
    }

    return { chunks, decode, decoder };
})();


/* ── tx_queue.js ── */
/* Очередь передачи uartN.tx с подтверждением.
 *
 * Прибор отвечает, сколько байт принял буфер порта ("written"); непринятое
 * остаётся в очереди и уходит следующим вызовом. Так набранное не теряется,
 * даже когда порт занят выталкиванием в линию. В полёте — одна порция. */
class TxQueue {
    constructor(chunk = 512) {
        this.CHUNK = chunk;
        this.queue = [];
        this.pending = null;     /* порция, которая ждёт ответа */
        this.seq = 0;
    }

    push(bytes) {
        for (const b of bytes) this.queue.push(b);
    }

    /* Следующая порция к отправке: {sid, b64} или null (пусто или ждём ответа) */
    take() {
        if (this.pending || !this.queue.length) return null;
        this.pending = this.queue.slice(0, this.CHUNK);
        return { sid: ++this.seq, b64: btoa(String.fromCharCode(...this.pending)) };
    }

    /* Отправить не удалось — порцию можно взять снова */
    fail() {
        this.pending = null;
    }

    /* Ответ прибора. → 'ignored' (ничего не ждали), 'retry' (порт не принял —
     * повторить позже), 'more' (в очереди ещё есть), 'idle' (всё ушло). */
    ack(written) {
        if (!this.pending) return 'ignored';
        const sent = this.pending;
        const n = Number(written) || 0;
        this.pending = null;
        if (n <= 0) return 'retry';
        this.queue.splice(0, Math.min(n, sent.length));
        return this.queue.length ? 'more' : 'idle';
    }

    clear() {
        this.queue = [];
        this.pending = null;
    }
}


/* ── session.js ── */
/* Сеанс терминала: логика без DOM, WebSocket и xterm — они приходят снаружи.
 *
 * Правила страницы:
 *   - в терминал попадают ТОЛЬКО данные порта; служебные сообщения живут в
 *     статусной строке подвала;
 *   - настройки порта выбираются ДО подключения, их применяет кнопка
 *     «Подключиться»; пока сеанс жив, списки заблокированы;
 *   - если настройки порта сменил кто-то другой (страница конфигурации,
 *     скрипт), терминал сообщает об этом, показывает новые настройки и рвёт
 *     сеанс: работать на других настройках нельзя.
 *
 * Зависимости (адаптеры — view_dom.js и page.js; в тестах — подделки):
 *   view     — setState(text, cls, channel), setCfgState(text),
 *              setConnectButton(on), setSettingsEnabled(on), readSettings(),
 *              renderSettings(ui), setPortSelect(n), renderEcho(on), focus(),
 *              write(text), setStats(packetCount)
 *   openSocket(url, {onOpen, onMessage(text), onClose(code)}) →
 *              {send(text), close(), isOpen()}
 *   timers   — setTimeout, clearTimeout, setInterval, clearInterval, now()
 *   storage  — get(key), set(key, value) (может бросить — приватный режим)
 *   random   — () → [0, 1)
 *   log      — {warn} (по умолчанию console)
 */

const STA_EXECUTING = '0x00000001';

class TerminalSession {
    constructor({ view, openSocket, timers, storage, random = Math.random, log = console }) {
        this.view = view;
        this.log = log;
        this.openSocket = openSocket;
        this.timers = timers;
        this.storage = storage;
        this.random = random;

        this.socket = null;
        this.isConnected = false;
        this.isRegistered = false;
        this.packetCount = 0;
        this.subscriptionSid = null;     /* подписка на приём порта */
        this.configSid = null;           /* подписка на настройки порта */
        /* Порт — 0 (uart0), 1 (uart1) или 2 (uart2); имя FID собирается из него.
         * Внимание: `parseInt(...) || 2` здесь нельзя — у uart0 номер 0, а он
         * ложный для `||`, и выбор молча превращался в uart2. */
        this.port = 2;
        /* Местное эхо: показывать набранное сразу, не дожидаясь эхо линии */
        this.localEcho = (this.storage.get('localEcho') !== '0');
        /* Настройки, которые мы применили (в виде прибора): с ними сравниваем
         * то, что приходит от устройства, чтобы заметить чужое вмешательство. */
        this.applied = null;
        this.applyAt = 0;
        this.cfgSid = this.newSid();
        this.tx = new TxQueue(512);
        /* Признак жизни и автопереподключение: сон ПК или потеря Wi-Fi рвут
         * сокет, и страница возвращает сессию сама. */
        this.KEEPALIVE_MS = 20000;
        this.KEEPALIVE_TIMEOUT_MS = 5000;
        /* Паузы переподключения. Прибор один и обслуживает всех клиентов
         * одной очередью отправки: мгновенное переподключение после неудачи
         * возвращается к нему сразу же и снова занимает его. Поэтому пауза
         * растёт, а после удачного открытия снова минимальна. */
        this.RECONNECT_STEPS_MS = [1000, 2000, 5000, 10000, 20000];
        this.reconnectAttempt = 0;
        this.keepAliveTimer = null;
        this.keepAliveTimeout = null;
        this.reconnectTimer = null;
        this.keepAlivePending = false;
        this.resubscribeTimer = null;
        this.wantConnected = false;
        this.reconnecting = false;
        this.url = null;
    }

    newSid() {
        return Math.floor(this.random() * 0xffff) + 1;
    }

    /* Имя сервиса для текущего канала: uart0.*, uart1.* или uart2.* */
    fid(action) {
        return `uart${this.port}.${action}`;
    }

    send(obj) {
        this.socket.send(JSON.stringify(obj));
    }

    socketOpen() {
        return !!this.socket && this.socket.isOpen();
    }

    /* ── действия пользователя ───────────────────────────────────────────── */

    /* Кнопка подключения: подключиться или отключиться. Пока идёт попытка
     * или ждём переподключения — тоже «отключиться»: иначе остановить
     * повторы нечем. */
    toggleConnect(url) {
        if (this.isConnected || this.socket || this.reconnecting) {
            this.wantConnected = false;
            this.cancelReconnect();
            this.disconnect('отключено пользователем');
        } else {
            this.wantConnected = true;
            this.connect(url);
        }
    }

    /* Кнопка местного эха: только показ набранного, к прибору не относится */
    toggleEcho() {
        this.localEcho = !this.localEcho;
        try { this.storage.set('localEcho', this.localEcho ? '1' : '0'); } catch (e) { /* не запомним */ }
        this.view.renderEcho(this.localEcho);
        this.view.focus();
    }

    /* Порт выбирается только ДО подключения. Number.isInteger, а не `|| 2`:
     * номер uart0 — ноль, то есть ложное значение. */
    selectPort(value) {
        const sel = parseInt(value, 10);
        this.port = Number.isInteger(sel) ? sel : 2;
        this.showChannel();
    }

    /* Вкладка снова видна. Свёрнутую вкладку НЕ отключаем: сеанс продолжается,
     * пока браузер её морозит, прибор кадры такому клиенту отбрасывает, а не
     * рвёт сеанс. После сна ПК соединение обычно уже мертво — проверяем. */
    onVisible() {
        if (!this.wantConnected || this.reconnecting) return;
        /* Вернулись — пауза снова минимальная: столько ждать незачем. */
        this.reconnectAttempt = 0;
        if (!this.socketOpen()) this.reconnect();
        else if (this.keepAlivePending) this.reconnect();
    }

    onOnline() {
        if (this.wantConnected) this.reconnect();
    }

    /* ── настройки ───────────────────────────────────────────────────────── */

    /* Настройки порта помним между открытиями страницы. Без сохранённых —
     * разумные умолчания (115200 8N1), а не первый пункт списка: иначе
     * подключение настраивало бы порт на 1200 бод. */
    loadSettings() {
        let saved = null;
        try { saved = JSON.parse(this.storage.get('termSettings') || 'null'); } catch (e) { saved = null; }

        if (saved) {
            this.view.renderSettings({ BR: saved.br, WL: saved.wl, PAR: saved.par,
                                       SB: saved.sb, MODE: saved.mode });
            /* Порт 0 — законное значение (uart0), поэтому проверяем на undefined,
             * а не на «ложность»: иначе сохранённый uart0 не восстанавливался. */
            if (saved.port !== undefined && saved.port !== null) {
                const p = parseInt(saved.port, 10);
                this.port = Number.isInteger(p) ? p : 2;
                this.view.setPortSelect(this.port);
            }
        } else {
            this.view.renderSettings({ BR: 115200 });
        }
        this.showChannel();
    }

    saveSettings(cfg) {
        try {
            this.storage.set('termSettings', JSON.stringify({
                br: cfg.BR, wl: cfg.WL, par: cfg.PAR, sb: cfg.SB,
                mode: cfg.MODE, port: this.port,
            }));
        } catch (e) { /* приватный режим — просто не запомним */ }
    }

    /* ── состояние: всё видно в подвале, терминал не засоряем ─────────────── */

    setState(text, cls) {
        this.view.setState(text, cls || '', `uart${this.port}`);
    }

    showChannel() {
        this.setState(this.isConnected ? 'подключено' : 'отключено', this.isConnected ? 'ok' : '');
    }

    /* ── подключение ─────────────────────────────────────────────────────── */

    /* Признак жизни: раз в KEEPALIVE_MS спрашиваем sys.info. Нет ответа за
     * KEEPALIVE_TIMEOUT_MS — связь мёртвая (полуоткрытый сокет после сна ПК
     * так и выглядит), переподключаемся. */
    startKeepAlive() {
        this.stopKeepAlive();
        this.keepAliveTimer = this.timers.setInterval(() => {
            if (!this.socketOpen() || this.keepAlivePending) return;
            this.keepAlivePending = true;
            this.send({ FID: 'sys.info', SID: this.newSid() });
            this.keepAliveTimeout = this.timers.setTimeout(() => {
                this.reconnect('связь не отвечает, переподключаюсь');
            }, this.KEEPALIVE_TIMEOUT_MS);
        }, this.KEEPALIVE_MS);
    }

    keepAliveAnswered() {
        this.keepAlivePending = false;
        this.timers.clearTimeout(this.keepAliveTimeout);
    }

    stopKeepAlive() {
        if (this.keepAliveTimer) {
            this.timers.clearInterval(this.keepAliveTimer);
            this.keepAliveTimer = null;
        }
        this.keepAliveAnswered();
    }

    /* Пауза растёт с каждой попыткой и сбрасывается, только когда прибор
     * подтвердил подписку: прибор, который принимает соединение и тут же
     * закрывает, иначе получал бы попытку каждую секунду. */
    reconnect(reason = 'связь пропала, переподключаюсь') {
        if (this.reconnecting || !this.wantConnected) return;
        this.reconnecting = true;
        this.disconnect(reason);
        this.view.setConnectButton(true);
        this.wantConnected = true;
        const step = Math.min(this.reconnectAttempt, this.RECONNECT_STEPS_MS.length - 1);
        const delay = this.RECONNECT_STEPS_MS[step];
        this.reconnectAttempt++;
        this.reconnectTimer = this.timers.setTimeout(() => {
            this.reconnecting = false;
            if (this.wantConnected && !this.socket) this.connect(this.url);
        }, delay);
    }

    cancelReconnect() {
        this.timers.clearTimeout(this.reconnectTimer);
        this.reconnecting = false;
        this.reconnectAttempt = 0;
    }

    /* События приходят только от текущего сокета: закрытие сокета, который
     * мы уже бросили (disconnect), не должно трогать новый сеанс. */
    connect(url) {
        this.url = url;
        this.setState('подключаемся…', '');
        this.view.setCfgState('');
        this.timers.clearTimeout(this.reconnectTimer);
        this.reconnecting = false;
        this.rx = RxFrame.decoder();
        let sock = null;
        const current = () => sock !== null && this.socket === sock;
        try {
            sock = this.openSocket(url, {
                onOpen: () => { if (current()) this.onOpen(); },
                onMessage: (text) => { if (current()) this.handleMessage(text); },
                onClose: (code, reason) => { if (current()) this.onClose(code, reason); },
            });
            this.socket = sock;
        } catch (error) {
            this.setState('ошибка подключения', 'err');
        }
    }

    onOpen() {
        this.isConnected = true;
        this.setState('подключено', 'ok');
        this.view.setSettingsEnabled(false);

        /* Сначала применяем выбранные настройки, потом подписываемся на
         * приём и на изменения настроек. */
        const cfg = this.view.readSettings();
        this.applied = UartSettings.asDevice(cfg);
        this.applyConfig(cfg);
        this.registerClient();
        this.subscribeConfig();
        this.startKeepAlive();
    }

    /* Сокет закрылся не по нашей воле. Сеанс был или мы уже переподключались —
     * возвращаем его сами; первая неудачная попытка пользователя — нет. */
    onClose(code, reason) {
        const wasConnected = this.isConnected;
        const retrying = this.reconnectAttempt > 0;
        this.socket = null;
        this.disconnect(null);
        if (!wasConnected) {
            if (this.wantConnected && retrying) this.reconnect();
            else this.setState('отключено', '');
            return;
        }
        /* Код 1006 — «связь пропала без закрытия»: так выглядит и уход ПК
         * в сон, и потеря Wi-Fi. Остальные коды присылает прибор. */
        const why = code === 1006 ? 'связь пропала (сон ПК/сеть)'
                                  : `закрыто прибором (код ${code})`;
        this.log.warn('WebSocket закрыт:', code, reason || '');
        if (this.wantConnected) this.reconnect(`отключено: ${why}, переподключаюсь`);
        else this.setState(`отключено: ${why}`, 'err');
    }

    applyConfig(cfg) {
        if (!this.socket) return;
        this.cfgSid = this.newSid();
        this.applyAt = this.timers.now();       /* чтобы отличить свой ответ от чужого */
        this.send({ FID: this.fid('config'), SID: this.cfgSid, ARG: cfg });
        this.saveSettings(cfg);
        this.view.setCfgState(UartSettings.format(cfg));
    }

    /* Подписка на приём порта: данные уходят кадром сразу по приходу, период
     * переспроса — только страховка, если кадр-побудка потеряется. */
    registerClient() {
        this.subscriptionSid = this.newSid();
        this.send({ FID: this.fid('rx'), SID: this.subscriptionSid, ARG: { RDL: 200 } });
        this.resubscribeTimer = this.timers.setTimeout(() => {
            if (!this.isRegistered && this.isConnected) this.registerClient();
        }, 3000);
    }

    /* Подписка на настройки порта: устройство рассылает их подписчикам, когда
     * настройки меняет кто-то другой. Редкий период — страховка. */
    subscribeConfig() {
        this.configSid = this.newSid();
        /* Подписка у config — кадр БЕЗ ARG: ARG без настроек прибор понимает
         * как «применить ничего» и завершает вызов (apih_uart.c). */
        this.send({ FID: this.fid('config'), SID: this.configSid });
    }

    /* Отписка — повтор кадра с тем же SID без ARG (§1.3, §3.5). */
    sendDelete(fid, sid) {
        if (!this.socket || sid === null) return;
        this.send({ FID: fid, SID: sid });
    }

    /* reason === null — состояние не трогать (его напишет вызывающий). */
    disconnect(reason) {
        this.stopKeepAlive();
        this.timers.clearTimeout(this.resubscribeTimer);
        this.sendDelete(this.fid('rx'), this.subscriptionSid);
        this.sendDelete(this.fid('config'), this.configSid);
        if (this.socket) {
            this.socket.close();
            this.socket = null;
        }
        this.isConnected = false;
        this.isRegistered = false;
        this.subscriptionSid = null;
        this.configSid = null;
        this.tx.clear();
        this.view.setSettingsEnabled(true);
        this.view.setConnectButton(false);
        if (reason !== null) this.setState(reason || 'отключено', reason ? 'err' : '');
    }

    /* ── приём ───────────────────────────────────────────────────────────── */

    handleMessage(data) {
        try {
            const packet = JSON.parse(data);
            this.packetCount++;
            this.view.setStats(this.packetCount);

            if (packet.FID === 'sys.info') {
                this.keepAliveAnswered();
                return;
            }

            /* Настройки порта: ответ на наше применение, ответ на переспрос
             * подписки или рассылка при чужом вмешательстве — всё приходит одним
             * видом кадра, разбираем по значениям. */
            if (packet.FID === this.fid('config') && packet.ARG && packet.ARG.BR !== undefined) {
                this.handleConfig(packet.ARG);
                return;
            }

            /* Подписка на приём: устройство подтверждает её статусом EXECUTING
             * (кадр со STA и без ARG). Данные приходят кадрами с ARG. */
            if (packet.FID === this.fid('rx')) {
                if (packet.STA !== undefined) {
                    if (packet.STA === STA_EXECUTING) {
                        this.isRegistered = true;
                        this.reconnectAttempt = 0;
                        this.timers.clearTimeout(this.resubscribeTimer);
                        this.view.setConnectButton(true);
                    }
                    return;
                }
                if (packet.ARG && this.isRegistered) this.processRx(packet.ARG);
                return;
            }

            /* Ответ на передачу: сколько порт принял. Остаток дошлём сами —
             * молча терять набранное нельзя. */
            if (packet.FID === this.fid('tx') && packet.ARG && packet.ARG.written !== undefined) {
                this.handleTxReply(packet.ARG);
                return;
            }
        } catch (error) {
            console.error('Ошибка обработки сообщения:', error);
        }
    }

    /* Настройки порта пришли от устройства. Если они не те, что мы применили,
     * значит их сменил кто-то другой: продолжать сеанс нельзя — данные пойдут
     * на других настройках, и разбирать их будет нечем. Показываем новые
     * настройки, обновляем списки и отключаемся с причиной в подвале. */
    handleConfig(cfg) {
        if (UartSettings.same(this.applied, cfg)) {
            this.view.setCfgState(UartSettings.format(cfg));
            return;
        }

        this.renderSettings(cfg);
        if (!this.isConnected) {
            /* Сеанса нет — просто показываем, что стоит на порту */
            this.view.setCfgState(UartSettings.format(cfg));
            return;
        }

        /* Ответ на наше собственное применение: прибор мог скорректировать
         * значение — это не чужое вмешательство, работать можно дальше. */
        if (this.applyAt && (this.timers.now() - this.applyAt) < 3000) {
            this.view.setCfgState(UartSettings.format(cfg));
            return;
        }

        /* Настройки сменил кто-то другой. Причину пишем только в подвал:
         * терминал показывает поток с линии, служебным сообщениям там не место. */
        this.disconnect(`настройки порта изменены (${UartSettings.format(cfg)})`);
    }

    renderSettings(cfg) {
        this.view.renderSettings(UartSettings.asUi(cfg));
        this.applied = UartSettings.asDevice(cfg);
    }

    processRx(arg) {
        for (const b64 of RxFrame.chunks(arg)) {
            try {
                this.view.write(this.rx.decode(b64));
            } catch (error) {
                console.error('Ошибка декодирования Base64:', error);
            }
        }
    }

    /* ── передача ────────────────────────────────────────────────────────── */

    handleUserInput(data) {
        if (!this.isConnected || !this.socket) return;

        /* Местное эхо: в однопроводном режиме ответное эхо приходит только пока
         * мы молчим, поэтому набранное показываем сами. */
        if (this.localEcho) {
            for (const ch of data) {
                if (ch === '\r' || ch === '\n') this.view.write('\r\n');
                else if (ch === '\x7f') this.view.write('\b \b');
                else if (ch >= ' ') this.view.write(ch);
            }
        }

        this.tx.push(new TextEncoder().encode(data));
        this.pumpTx();
    }

    pumpTx() {
        if (!this.socket || !this.isConnected) return;
        const portion = this.tx.take();
        if (!portion) return;
        try {
            this.send({ FID: this.fid('tx'), SID: portion.sid, ARG: portion.b64 });
        } catch (error) {
            this.tx.fail();
            this.setState('ошибка отправки', 'err');
        }
    }

    handleTxReply(arg) {
        const next = this.tx.ack(arg.written);
        /* Буфер порта полон — прибор честно сказал «не принял». Пробуем
         * снова чуть позже, не выбрасывая данные. */
        if (next === 'retry') this.timers.setTimeout(() => this.pumpTx(), 20);
        /* остаток (или следующая порция) — сразу, без ожидания */
        else if (next === 'more') this.timers.setTimeout(() => this.pumpTx(), 0);
    }
}


/* ── view_dom.js ── */
/* Вид терминала в DOM: только показ и чтение элементов, решений здесь нет —
 * их принимает TerminalSession. Проверяется e2e-тестами в браузере. */
class TerminalDomView {
    constructor(doc, term) {
        this.doc = doc;
        this.term = term;
    }

    el(id) {
        return this.doc.getElementById(id);
    }

    setState(text, cls, channel) {
        const el = this.el('status-text');
        el.textContent = text;
        el.className = cls || '';
        const ch = this.el('channel-name');
        if (ch) ch.textContent = channel;
    }

    setCfgState(text) {
        const el = this.el('cfg-state');
        if (el) el.textContent = text;
    }

    /* Кнопка подключения: зелёная «Подключиться», пока связи нет, и красная
     * «Отключиться», когда она есть. Подпись и цвет меняются вместе. */
    setConnectButton(connected) {
        const btn = this.el('connect-btn');
        if (!btn) return;
        btn.textContent = connected ? 'Отключиться' : 'Подключиться';
        btn.classList.toggle('connected', !!connected);
    }

    /* Пока сеанс жив, настройки порта менять нельзя: списки заблокированы. */
    setSettingsEnabled(on) {
        for (const id of ['port-sel', 'mode-sel', 'baud-sel', 'bits-sel', 'par-sel', 'stop-sel']) {
            const el = this.el(id);
            if (el) el.disabled = !on;
        }
    }

    /* Настройки из списков в виде ARG сервиса uartN.config (WL — числом бит). */
    readSettings() {
        const num = id => parseInt(this.el(id).value, 10);
        return { BR: num('baud-sel'), WL: num('bits-sel'), PAR: num('par-sel'),
                 SB: num('stop-sel'), MODE: num('mode-sel') };
    }

    /* Поставить в списки то, что задано (undefined/null — не трогать). */
    renderSettings(cfg) {
        const set = (id, v) => {
            const el = this.el(id);
            if (el && v !== undefined && v !== null) el.value = String(v);
        };
        set('baud-sel', cfg.BR);
        set('bits-sel', cfg.WL);
        set('par-sel', cfg.PAR);
        set('stop-sel', cfg.SB);
        set('mode-sel', cfg.MODE);
    }

    setPortSelect(port) {
        const el = this.el('port-sel');
        if (el) el.value = String(port);
    }

    renderEcho(on) {
        const btn = this.el('echo-btn');
        btn.textContent = on ? 'Эхо: вкл' : 'Эхо: выкл';
        btn.classList.toggle('on', on);
    }

    focus() {
        this.term.focus();
    }

    write(text) {
        this.term.write(text);
    }

    setStats(packetCount) {
        this.el('packet-count').textContent = packetCount;
        this.el('last-activity').textContent = new Date().toLocaleTimeString();
    }
}

/* ── page.js ── */
/* Сборка страницы терминала: xterm, DOM, WebSocket, таймеры и localStorage
 * браузера подключаются к TerminalSession. Логики здесь нет — она в
 * session.js и gateway_url.js. */

/* WebSocket браузера в виде, который ждёт TerminalSession */
function openBrowserSocket(url, h) {
    const ws = new WebSocket(url);
    ws.onopen = () => h.onOpen();
    ws.onmessage = (event) => h.onMessage(event.data);
    ws.onclose = (event) => h.onClose(event.code, event.reason);
    /* У события error нет внятного текста, и приходит оно в том числе тогда,
     * когда соединение закрыли МЫ САМИ: состояние пишет обработчик закрытия. */
    ws.onerror = () => {};
    return {
        send: (text) => ws.send(text),
        close: () => ws.close(),
        isOpen: () => ws.readyState === WebSocket.OPEN,
    };
}

const browserTimers = {
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (id) => clearTimeout(id),
    setInterval: (fn, ms) => setInterval(fn, ms),
    clearInterval: (id) => clearInterval(id),
    now: () => Date.now(),
};

const browserStorage = {
    get: (key) => localStorage.getItem(key),
    set: (key, value) => localStorage.setItem(key, value),
};

class ESP32Terminal {
    constructor() {
        this.initTerminal();
        this.view = new TerminalDomView(document, this.term);
        this.session = new TerminalSession({
            view: this.view,
            openSocket: openBrowserSocket,
            timers: browserTimers,
            storage: browserStorage,
        });
        this.bindEvents();
        this.session.loadSettings();
    }

    initTerminal() {
        this.term = new Terminal({
            cursorBlink: true,
            cursorStyle: 'block',
            fontSize: 14,
            fontFamily: 'Consolas, "Courier New", monospace',
            theme: {
                background: '#0a0a0f',
                foreground: '#e0e0e0',
                cursor: '#4fc3f7',
                black: '#000000',
                red: '#ff5252',
                green: '#69f0ae',
                yellow: '#ffd740',
                blue: '#448aff',
                magenta: '#e040fb',
                cyan: '#18ffff',
                white: '#ffffff',
                brightBlack: '#616161',
                brightRed: '#ff867c',
                brightGreen: '#b9f6ca',
                brightYellow: '#ffff6e',
                brightBlue: '#82b1ff',
                brightMagenta: '#ea80fc',
                brightCyan: '#a7ffeb',
                brightWhite: '#f5f5f5'
            }
        });

        this.fitAddon = new FitAddon.FitAddon();
        this.term.loadAddon(this.fitAddon);

        const terminalElement = document.getElementById('terminal');
        terminalElement.innerHTML = '';
        this.term.open(terminalElement);

        setTimeout(() => {
            try {
                this.fitAddon.fit();
                this.term.focus();
                this.term.refresh(0, this.term.rows - 1);
            } catch (error) {
                console.error('Ошибка при инициализации терминала:', error);
            }
        }, 100);

        this.term.onData((data) => this.session.handleUserInput(data));
    }

    bindEvents() {
        const s = this.session;
        this.view.setConnectButton(false);
        document.getElementById('connect-btn').addEventListener('click',
            () => s.toggleConnect(gatewayUrl(location)));

        this.view.renderEcho(s.localEcho);
        document.getElementById('echo-btn').addEventListener('click', () => s.toggleEcho());

        document.getElementById('port-sel').addEventListener('change',
            () => s.selectPort(document.getElementById('port-sel').value));

        /* После сна ПК или пропажи сети соединение обычно уже мертво, но
         * страница об этом не знает: проверяем при возврате вкладки и сети. */
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') s.onVisible();
        });
        window.addEventListener('online', () => s.onOnline());

        window.addEventListener('resize', () => {
            if (this.fitAddon) this.fitAddon.fit();
        });
    }
}
