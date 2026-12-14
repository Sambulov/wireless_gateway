/* Сборка страницы терминала: xterm, DOM, WebSocket, таймеры и localStorage
 * браузера подключаются к TerminalSession. Логики здесь нет — она в
 * session.js и ../gateway_url.js. */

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
