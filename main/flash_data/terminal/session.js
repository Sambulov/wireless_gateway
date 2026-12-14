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
/* В браузере UartSettings, RxFrame и TxQueue объявлены скриптами раньше этого
 * (index.html), в node их надо загрузить: объявлять их здесь нельзя —
 * в браузере это повторное объявление и SyntaxError. */
if (typeof module !== 'undefined') {
    Object.assign(globalThis, require('./uart_settings.js'), require('./rx_frame.js'),
                  require('./tx_queue.js'));
}

const STA_EXECUTING = '0x00000001';
const PORTS = 3;                        /* uart0..uart2, как в списке портов */

/* Номер порта из списка или сохранённого: не число или не из списка — uart2.
 * Number.isInteger, а не `|| 2`: номер uart0 — ноль, то есть ложное значение. */
function portOf(value) {
    const p = parseInt(value, 10);
    return (Number.isInteger(p) && p >= 0 && p < PORTS) ? p : 2;
}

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

    /* Порт выбирается только ДО подключения. */
    selectPort(value) {
        this.port = portOf(value);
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
                this.port = portOf(saved.port);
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
            this.view.setConnectButton(true);   /* нажатие теперь прервёт попытку */
        } catch (error) {
            this.setState('ошибка подключения', 'err');
        }
    }

    onOpen() {
        this.isConnected = true;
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
                        this.setState('подключено', 'ok');
                    } else if (!this.isRegistered) {
                        /* Отказ видно в подвале; переподписка через 3 с идёт дальше. */
                        const sta = (typeof packet.STA === 'string') ? packet.STA : '?';
                        this.setState(`приём не подписан (STA ${sta}), повторяю`, 'err');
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
        /* Не настройки порта (поле не того типа или вне набора) — показать как
         * есть, с «?», но не ставить в списки и не считать чужой сменой. */
        if (!UartSettings.valid(cfg)) {
            this.view.setCfgState(UartSettings.format(cfg));
            return;
        }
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

if (typeof module !== 'undefined') module.exports = { TerminalSession };   // для тестов в node
