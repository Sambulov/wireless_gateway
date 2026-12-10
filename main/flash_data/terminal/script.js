/* Терминал шлюза: экран xterm, настройки порта в подвале, состояние — там же.
 *
 * Правила страницы:
 *   - в терминал попадают ТОЛЬКО данные порта; служебные сообщения живут в
 *     статусной строке подвала;
 *   - настройки порта выбираются ДО подключения, их применяет кнопка
 *     «Подключиться»; пока сеанс жив, списки заблокированы;
 *   - если настройки порта сменил кто-то другой (страница конфигурации,
 *     скрипт), терминал сообщает об этом, показывает новые настройки и рвёт
 *     сеанс: работать на других настройках нельзя. */
class ESP32Terminal {
    constructor() {
        this.term = null;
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
        this.localEcho = (localStorage.getItem('localEcho') !== '0');
        /* Настройки, которые мы применили: с ними сравниваем то, что приходит
         * от устройства, чтобы заметить чужое вмешательство. */
        this.applied = null;
        this.cfgSid = Math.floor(Math.random() * 0xffff) + 1;
        /* Очередь передачи: прибор подтверждает приём данных числом принятых
         * байт ("written"), а не принятое остаётся в очереди и уходит следующим
         * вызовом. Так набранное не теряется, даже если буфер порта полон. */
        this.txQueue = [];
        this.txPending = null;           /* сколько байт уже отправлено и ждёт ответа */
        this.txSeq = 0;
        this.TX_CHUNK = 512;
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
        this.keepAlivePending = false;
        this.wantConnected = false;
        this.reconnecting = false;
        this.initTerminal();
        this.bindEvents();
        this.loadSettings();
    }

    /* Имя сервиса для текущего канала: uart1.* или uart2.* */
    fid(action) {
        return `uart${this.port}.${action}`;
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

        this.term.onData((data) => {
            this.handleUserInput(data);
        });
    }

    bindEvents() {
        this.renderConnectButton(false);
        document.getElementById('connect-btn').addEventListener('click', () => {
            if (this.isConnected) {
                this.wantConnected = false;
                this.disconnect('отключено пользователем');
            } else {
                this.wantConnected = true;
                this.connect();
            }
        });

        // Кнопка местного эха: только показ набранного, к прибору не относится
        const echoBtn = document.getElementById('echo-btn');
        this.renderEchoButton();
        echoBtn.addEventListener('click', () => {
            this.localEcho = !this.localEcho;
            localStorage.setItem('localEcho', this.localEcho ? '1' : '0');
            this.renderEchoButton();
            this.term.focus();
        });

        // Порт выбирается только ДО подключения
        document.getElementById('port-sel').addEventListener('change', () => {
            /* Number.isInteger, а не `|| 2`: номер uart0 — ноль, то есть ложное
             * значение, и выбор uart0 молча превращался в uart2. */
            const sel = parseInt(document.getElementById('port-sel').value, 10);
            this.port = Number.isInteger(sel) ? sel : 2;
            this.showChannel();
        });

        /* После сна ПК или пропажи сети соединение обычно уже мертво, но
         * страница об этом не знает: проверяем при возврате вкладки и сети.
         *
         * Свёрнутую вкладку НЕ отключаем: сеанс продолжается, данные порта
         * продолжают приходить и копятся в терминале. Пока вкладка скрыта,
         * браузер замораживает её и не вычитывает сокет — прибор это терпит,
         * кадры для такого клиента он отбрасывает, а не рвёт сеанс. */
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState !== 'visible') return;
            if (!this.wantConnected || this.reconnecting) return;
            /* Вернулись — пауза снова минимальная: столько ждать незачем. */
            this.reconnectAttempt = 0;
            if (!this.socket || this.socket.readyState !== WebSocket.OPEN)
                this.reconnect();
            else if (this.keepAlivePending)
                this.reconnect();
        });
        window.addEventListener('online', () => {
            if (this.wantConnected) this.reconnect();
        });

        window.addEventListener('resize', () => {
            if (this.fitAddon) this.fitAddon.fit();
        });
    }

    renderEchoButton() {
        const btn = document.getElementById('echo-btn');
        btn.textContent = this.localEcho ? 'Эхо: вкл' : 'Эхо: выкл';
        btn.classList.toggle('on', this.localEcho);
    }

    /* Настройки порта помним между открытиями страницы. Без сохранённых —
     * разумные умолчания (115200 8N1), а не первый пункт списка: иначе
     * подключение настраивало бы порт на 1200 бод. */
    loadSettings() {
        let saved = null;
        try { saved = JSON.parse(localStorage.getItem('termSettings') || 'null'); }
        catch (e) { saved = null; }

        const put = (id, v) => {
            const el = document.getElementById(id);
            if (el && v !== undefined && v !== null) el.value = String(v);
        };
        if (saved) {
            put('baud-sel', saved.br);
            put('bits-sel', saved.wl);
            put('par-sel', saved.par);
            put('stop-sel', saved.sb);
            put('mode-sel', saved.mode);
            /* Порт 0 — законное значение (uart0), поэтому проверяем на undefined,
             * а не на «ложность»: иначе сохранённый uart0 не восстанавливался. */
            if (saved.port !== undefined && saved.port !== null) {
                const p = parseInt(saved.port, 10);
                this.port = Number.isInteger(p) ? p : 2;
                put('port-sel', this.port);
            }
        } else {
            put('baud-sel', 115200);
        }
        this.showChannel();
    }

    saveSettings(cfg) {
        try {
            localStorage.setItem('termSettings', JSON.stringify({
                br: cfg.BR, wl: cfg.WL, par: cfg.PAR, sb: cfg.SB,
                mode: cfg.MODE, port: this.port,
            }));
        } catch (e) { /* приватный режим — просто не запомним */ }
    }

    /* Настройки из списков в виде ARG сервиса uartN.config. */
    settingsFromUi() {
        const num = id => parseInt(document.getElementById(id).value, 10);
        return {
            BR: num('baud-sel'),
            WL: num('bits-sel'),
            PAR: num('par-sel'),
            SB: num('stop-sel'),
            MODE: num('mode-sel'),
        };
    }

    /* Настройки в том виде, в каком их присылает устройство: биты данных оно
     * отдаёт кодом перечисления (1 — восемь, 0 — семь), а в списке стоят сами
     * биты (8 и 7). Без приведения «свои» настройки не совпадали бы с ответом,
     * и страница принимала бы собственное применение за чужое вмешательство. */
    settingsAsDevice(cfg) {
        return {
            BR: cfg.BR, PAR: cfg.PAR, SB: cfg.SB, MODE: cfg.MODE,
            WL: (cfg.WL === 8 || cfg.WL === 1) ? 1 : 0,
        };
    }

    /* Строка настроек как её принято писать у последовательных портов: 8N1. */
    formatSettings(cfg) {
        const bits = (cfg.WL === 8 || cfg.WL === 1) ? 8 : 7;
        const par = ['N', 'O', 'E'][cfg.PAR] || '?';
        const stop = (cfg.SB === 3) ? '1.5' : String(cfg.SB);
        /* Режимы: 0 — дуплекс, 1 — полудуплекс, 2 — однопроводный. */
        const mode = ['дуплекс', 'полудуплекс', 'однопроводный'][cfg.MODE] || 'дуплекс';
        return `${cfg.BR} бод, ${bits}${par}${stop}, ${mode}`;
    }

    /* ── состояние: всё видно в подвале, терминал не засоряем ─────────────── */

    setState(text, cls) {
        const el = document.getElementById('status-text');
        el.textContent = text;
        el.className = cls || '';
        const res = document.getElementById('channel-name');
        if (res) res.textContent = `uart${this.port}`;
    }

    showChannel() {
        this.setState(this.isConnected ? 'подключено' : 'отключено',
                       this.isConnected ? 'ok' : '');
    }

    setCfgState(text) {
        const el = document.getElementById('cfg-state');
        if (el) el.textContent = text;
    }

    /* Пока сеанс жив, настройки порта менять нельзя: списки заблокированы. */
    setSettingsEnabled(on) {
        for (const id of ['port-sel', 'mode-sel', 'baud-sel', 'bits-sel', 'par-sel', 'stop-sel']) {
            const el = document.getElementById(id);
            if (el) el.disabled = !on;
        }
    }

    /* ── подключение ─────────────────────────────────────────────────────── */

    /* Признак жизни: раз в KEEPALIVE_MS спрашиваем sys.info. Ответ приходит —
     * сессия жива; нет ответа за KEEPALIVE_TIMEOUT_MS — считаем связь мёртвой
     * (полуоткрытый сокет после сна ПК так и выглядит) и переподключаемся. */
    startKeepAlive() {
        this.stopKeepAlive();
        this.keepAliveTimer = setInterval(() => {
            if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return;
            if (this.keepAlivePending) {
                this.setState('связь не отвечает', 'err');
                this.reconnect();
                return;
            }
            this.keepAlivePending = true;
            this.socket.send(JSON.stringify({
                FID: 'sys.info', SID: Math.floor(Math.random() * 0xffff) + 1,
            }));
            setTimeout(() => { this.keepAlivePending = false; }, this.KEEPALIVE_TIMEOUT_MS);
        }, this.KEEPALIVE_MS);
    }

    stopKeepAlive() {
        if (this.keepAliveTimer) {
            clearInterval(this.keepAliveTimer);
            this.keepAliveTimer = null;
        }
        this.keepAlivePending = false;
    }

    /* Переподключение после сна ПК или потери сети: страница сама возвращает
     * сессию, пользователю не надо жать кнопку. */
    reconnect() {
        if (this.reconnecting || !this.wantConnected) return;
        this.reconnecting = true;
        this.disconnect('связь пропала, переподключаюсь');
        this.wantConnected = true;
        const step = Math.min(this.reconnectAttempt,
                              this.RECONNECT_STEPS_MS.length - 1);
        const delay = this.RECONNECT_STEPS_MS[step];
        this.reconnectAttempt++;
        setTimeout(() => {
            this.reconnecting = false;
            if (this.wantConnected && !this.isConnected) this.connect();
        }, delay);
    }

    /* Кнопка подключения: зелёная «Подключиться», пока связи нет, и красная
     * «Отключиться», когда она есть. Подпись и цвет всегда меняются вместе —
     * поэтому одним методом, а не по местам вызовов. */
    renderConnectButton(connected) {
        const btn = document.getElementById('connect-btn');
        if (!btn) return;
        btn.textContent = connected ? 'Отключиться' : 'Подключиться';
        btn.classList.toggle('connected', !!connected);
    }

    async connect() {
        /* Адрес не спрашиваем: страница открыта с прибора, значит и WebSocket
         * на нём же (порт 81 — CONFIG_WEB_SOCKET_SERVER_PORT; под QEMU страница
         * на 8080, WebSocket проброшен на 8081). ?gw=ws://… — шлюз задан явно:
         * так страницу открывают на поддельном шлюзе (web/gw). Принимается
         * только тот же хост, что у страницы, или loopback: иначе ссылка
         * ?gw=ws://чужой/… уводила бы всё набранное на чужой сервер. */
        const wsPort = (location.port === '8080') ? 8081 : 81;
        let url = `ws://${location.hostname}:${wsPort}/api`;
        const gw = new URLSearchParams(location.search).get('gw');
        if (gw) {
            try {
                const u = new URL(gw);
                const local = ['127.0.0.1', 'localhost', '[::1]'];
                if ((u.protocol === 'ws:' || u.protocol === 'wss:')
                    && (u.hostname === location.hostname || local.includes(u.hostname)))
                    url = gw;
            } catch (e) { /* не адрес — остаёмся на приборе */ }
        }

        this.setState('подключаемся…', '');
        this.setCfgState('');

        try {
            this.socket = new WebSocket(url);

            this.socket.onopen = () => {
                this.isConnected = true;
                this.reconnectAttempt = 0;   /* связь есть — пауза минимальная */
                this.setState('подключено', 'ok');
                this.setSettingsEnabled(false);

                /* Сначала применяем выбранные настройки, потом подписываемся на
                 * приём и на изменения настроек. */
                const cfg = this.settingsFromUi();
                this.applied = this.settingsAsDevice(cfg);
                this.applyConfig(cfg);
                this.registerClient();
                this.subscribeConfig();
                this.startKeepAlive();
            };

            this.socket.onmessage = (event) => {
                this.handleWebSocketMessage(event.data);
            };

            this.socket.onclose = (event) => {
                const wasConnected = this.isConnected;
                this.isConnected = false;
                this.isRegistered = false;
                this.subscriptionSid = null;
                this.configSid = null;
                this.txQueue = [];
                this.txPending = null;
                this.setSettingsEnabled(true);
                this.renderConnectButton(false);
                if (this.closing) {          /* причину уже написали в disconnect() */
                    this.closing = false;
                } else if (wasConnected) {
                    /* Код 1006 — «связь пропала без закрытия»: так выглядит и
                     * уход ПК в сон, и потеря Wi-Fi. Остальные коды присылает
                     * прибор, и по ним видно, закрыл он сессию или нет. */
                    const why = event.code === 1006 ? 'связь пропала (сон ПК/сеть)'
                                                    : `закрыто прибором (код ${event.code})`;
                    this.setState(`отключено: ${why}`, 'err');
                    console.warn('WebSocket закрыт:', event.code, event.reason || '');
                } else {
                    this.setState('отключено', '');
                }
                this.stopKeepAlive();
            };

            /* У события error нет внятного текста, и приходит оно в том числе
             * тогда, когда соединение закрыли МЫ САМИ (после disconnect) —
             * поэтому статус здесь не трогаем: состояние и причину пишет
             * обработчик закрытия или сам disconnect(). */
            this.socket.onerror = () => {};

        } catch (error) {
            this.setState('ошибка подключения', 'err');
        }
    }

    applyConfig(cfg) {
        if (!this.socket) return;
        this.cfgSid = Math.floor(Math.random() * 0xffff) + 1;
        this.applyAt = Date.now();       /* чтобы отличить свой ответ от чужого */
        this.socket.send(JSON.stringify({
            FID: this.fid('config'), SID: this.cfgSid, ARG: cfg,
        }));
        this.saveSettings(cfg);
        this.setCfgState(this.formatSettings(cfg));
    }

    /* Подписка на приём порта: данные уходят кадром сразу по приходу, период
     * переспроса — только страховка, если кадр-побудка потеряется. */
    registerClient() {
        this.subscriptionSid = Math.floor(Math.random() * 0xffff) + 1;
        this.socket.send(JSON.stringify({
            FID: this.fid('rx'),
            SID: this.subscriptionSid,
            ARG: { RDL: 200 }
        }));

        this.resubscribeTimer = setTimeout(() => {
            if (!this.isRegistered && this.isConnected) this.registerClient();
        }, 3000);
    }

    /* Подписка на настройки порта: устройство рассылает их подписчикам, когда
     * настройки меняет кто-то другой. Редкий период — страховка. */
    subscribeConfig() {
        this.configSid = Math.floor(Math.random() * 0xffff) + 1;
        this.socket.send(JSON.stringify({
            FID: this.fid('config'),
            SID: this.configSid,
            ARG: { RDL: 2000 }
        }));
    }

    /* Отписка — повтор кадра с тем же SID без ARG (§1.3, §3.5). */
    sendDelete(fid, sid) {
        if (!this.socket || sid === null) return;
        this.socket.send(JSON.stringify({ FID: fid, SID: sid }));
    }

    disconnect(reason) {
        /* Причину отключения пишем мы, а не обработчик закрытия: иначе оно
         * затрёт её своим «связь оборвана». */
        this.closing = true;
        this.stopKeepAlive();
        clearTimeout(this.resubscribeTimer);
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
        this.setSettingsEnabled(true);
        this.renderConnectButton(false);
        this.setState(reason || 'отключено', reason ? 'err' : '');
    }

    /* ── приём ───────────────────────────────────────────────────────────── */

    handleWebSocketMessage(data) {
        try {
            const packet = JSON.parse(data);
            this.packetCount++;
            document.getElementById('packet-count').textContent = this.packetCount;
            document.getElementById('last-activity').textContent = new Date().toLocaleTimeString();

            /* Настройки порта: ответ на наше применение, ответ на переспрос
             * подписки или рассылка при чужом вмешательстве — всё приходит одним
             * видом кадра, разбираем по значениям. */
            if (packet.FID === this.fid('config') && packet.ARG
                && packet.ARG.BR !== undefined) {
                this.handleConfig(packet.ARG);
                return;
            }

            /* Подписка на приём: устройство подтверждает её статусом EXECUTING
             * (кадр со STA и без ARG). Данные приходят кадрами с ARG. */
            if (packet.FID === this.fid('rx')) {
                if (packet.STA !== undefined) {
                    if (packet.STA === "0x00000001") {
                        this.isRegistered = true;
                        clearTimeout(this.resubscribeTimer);
                        this.renderConnectButton(true);
                    }
                    return;
                }
                if (packet.ARG && this.isRegistered) {
                    this.processUARTData(packet.ARG);
                }
                return;
            }

            /* Ответ на передачу: сколько порт принял. Остаток дошлём сами —
             * молча терять набранное нельзя. */
            if (packet.FID === this.fid('tx') && packet.ARG
                && packet.ARG.written !== undefined) {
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
        const same = this.applied
            && this.applied.BR === cfg.BR && this.applied.WL === cfg.WL
            && this.applied.PAR === cfg.PAR && this.applied.SB === cfg.SB
            && this.applied.MODE === cfg.MODE;

        if (same) {
            this.setCfgState(this.formatSettings(cfg));
            return;
        }

        this.renderSettings(cfg);
        if (!this.isConnected) {
            /* Сеанса нет — просто показываем, что стоит на порту */
            this.applied = this.settingsAsDevice(cfg);
            this.setCfgState(this.formatSettings(cfg));
            return;
        }

        /* Ответ на наше собственное применение: прибор мог скорректировать
         * значение (например, режим/биты он приводит к своим кодам) — это не
         * чужое вмешательство, работать можно дальше. Просто принимаем то, что
         * стоит на порту. */
        if (this.applyAt && (Date.now() - this.applyAt) < 3000) {
            this.applied = this.settingsAsDevice(cfg);
            this.setCfgState(this.formatSettings(cfg));
            return;
        }

        /* Настройки сменил кто-то другой: продолжать нельзя — данные пойдут на
         * других настройках. Причину пишем только в подвал: терминал показывает
         * поток с линии, служебным сообщениям там не место. */
        this.disconnect(`настройки порта изменены (${this.formatSettings(cfg)})`);
    }

    renderSettings(cfg) {
        const set = (id, value) => {
            const el = document.getElementById(id);
            if (el && value !== undefined && value !== null) el.value = String(value);
        };
        set('baud-sel', cfg.BR);
        /* В ответе WL — значение перечисления (0 — 7 бит, 1 — 8 бит) */
        set('bits-sel', (cfg.WL === 8 || cfg.WL === 1) ? 8 : 7);
        set('par-sel', cfg.PAR);
        set('stop-sel', cfg.SB);
        set('mode-sel', cfg.MODE);
        this.applied = this.settingsAsDevice(cfg);
    }

    /* Кадр приёма: {"RX":"<base64>[<спецсимвол><base64>]…"}. В данных два
     * спецсимвола, которых не бывает в base64:
     *   '#' — передача на линии закончилась (idle), кадр закрыт;
     *   '~' — здесь потеряли часть данных.
     * Кусок без разделителя — продолжение предыдущего: длинный кадр приходит
     * частями. Терминалу деление не нужно, он пишет байты подряд, поэтому
     * спецсимволы из потока выбрасываются (по ним кадры делят протоколы на
     * странице). Принимаем и старую форму — голую строку base64. */
    processUARTData(arg) {
        const raw = (typeof arg === 'string') ? arg : (arg.RX || '');
        for (const base64Data of raw.split(/[#~]/)) {
            if (base64Data) this.writeBytes(base64Data);
        }
    }

    writeBytes(base64Data) {
        try {
            const binaryString = atob(base64Data);
            const bytes = new Uint8Array(binaryString.length);
            for (let i = 0; i < binaryString.length; i++) {
                bytes[i] = binaryString.charCodeAt(i);
            }
            this.term.write(new TextDecoder().decode(bytes));
        } catch (error) {
            console.error('Ошибка декодирования Base64:', error);
        }
    }

    /* ── передача ────────────────────────────────────────────────────────── */

    handleUserInput(data) {
        if (!this.isConnected || !this.socket) return;

        /* Местное эхо: в однопроводном режиме ответное эхо приходит только пока
         * мы молчим, поэтому набранное показываем сами. */
        if (this.localEcho) {
            for (const ch of data) {
                if (ch === '\r' || ch === '\n') this.term.write('\r\n');
                else if (ch === '\x7f') this.term.write('\b \b');
                else if (ch >= ' ') this.term.write(ch);
            }
        }

        const encodedData = new TextEncoder().encode(data);
        this.txQueue.push(...encodedData);
        this.pumpTx();
    }

    /* Отправка порциями с подтверждением. Прибор отвечает, сколько байт принял
     * буфер порта; непринятое остаётся в очереди — поэтому ни один набранный
     * символ не пропадает, даже когда порт занят выталкиванием в линию. */
    pumpTx() {
        if (!this.socket || !this.isConnected || this.txPending) return;
        if (!this.txQueue.length) return;
        const chunk = this.txQueue.slice(0, this.TX_CHUNK);
        const base64String = btoa(String.fromCharCode(...chunk));
        this.txPending = chunk;
        try {
            this.socket.send(JSON.stringify({
                FID: this.fid('tx'),
                SID: ++this.txSeq,
                ARG: base64String
            }));
        } catch (error) {
            this.txPending = null;
            this.setState('ошибка отправки', 'err');
        }
    }

    handleTxReply(arg) {
        if (!this.txPending) return;
        const sent = this.txPending;
        const written = Number(arg.written) || 0;
        this.txPending = null;
        if (written > 0) {
            this.txQueue.splice(0, Math.min(written, sent.length));
        } else {
            /* Буфер порта полон — прибор честно сказал «не принял». Пробуем
             * снова чуть позже, не выбрасывая данные. */
            setTimeout(() => this.pumpTx(), 20);
            return;
        }
        if (this.txQueue.length) {
            /* остаток (или следующая порция) — сразу, без ожидания */
            setTimeout(() => this.pumpTx(), 0);
        }
    }
}
