/* Подделки для TerminalSession: вид, сокет, часы, хранилище. */

class FakeClock {
    constructor() { this.t = 1_000_000; this.seq = 0; this.timers = new Map(); }
    now() { return this.t; }
    setTimeout(fn, ms) { const id = ++this.seq; this.timers.set(id, { fn, at: this.t + ms }); return id; }
    setInterval(fn, ms) { const id = ++this.seq; this.timers.set(id, { fn, at: this.t + ms, every: ms }); return id; }
    clearTimeout(id) { this.timers.delete(id); }
    clearInterval(id) { this.timers.delete(id); }
    /* Время вперёд на ms, таймеры — по порядку срабатывания */
    advance(ms) {
        const end = this.t + ms;
        for (;;) {
            let next = null;
            for (const [id, tm] of this.timers) if (tm.at <= end && (!next || tm.at < next[1].at)) next = [id, tm];
            if (!next) break;
            const [id, tm] = next;
            this.t = tm.at;
            if (tm.every) tm.at += tm.every; else this.timers.delete(id);
            tm.fn();
        }
        this.t = end;
    }
    api() {
        return { setTimeout: (f, m) => this.setTimeout(f, m), clearTimeout: (i) => this.clearTimeout(i),
                 setInterval: (f, m) => this.setInterval(f, m), clearInterval: (i) => this.clearInterval(i),
                 now: () => this.now() };
    }
}

class FakeView {
    constructor(ui = { BR: 115200, WL: 8, PAR: 0, SB: 1, MODE: 0 }) {
        this.ui = { ...ui }; this.screen = ''; this.state = null; this.cfgState = '';
        this.connected = false; this.enabled = true; this.echo = null; this.port = null; this.stats = 0;
    }
    setState(text, cls, channel) { this.state = { text, cls, channel }; }
    setCfgState(text) { this.cfgState = text; }
    setConnectButton(on) { this.connected = on; }
    setSettingsEnabled(on) { this.enabled = on; }
    readSettings() { return { ...this.ui }; }
    renderSettings(cfg) { for (const k of Object.keys(cfg)) if (cfg[k] !== undefined && cfg[k] !== null) this.ui[k] = cfg[k]; }
    setPortSelect(n) { this.port = n; }
    renderEcho(on) { this.echo = on; }
    focus() {}
    write(text) { this.screen += text; }
    setStats(n) { this.stats = n; }
}

/* Сокет как у браузера: doOpen() — открылся, recv() — кадр от прибора,
 * drop(code) — оборван. close() открытого сокета присылает onClose(1005)
 * асинхронно (следующим тиком часов), закрытого — ничего. send() в
 * CONNECTING бросает исключение, в CLOSED молча теряет кадр — как WebSocket. */
class FakeSockets {
    constructor(clock) { this.all = []; this.clock = clock; }
    get last() { return this.all[this.all.length - 1]; }
    factory() {
        return (url, h) => {
            const s = { url, h, sent: [], open: false, closed: false };
            s.send = (text) => {
                if (!s.open && !s.closed) throw new Error('InvalidStateError: still CONNECTING');
                if (s.open) s.sent.push(JSON.parse(text));      /* закрытый — молча теряет */
            };
            s.close = () => {
                if (s.closed) return;
                const wasOpen = s.open;
                s.closed = true; s.open = false;
                if (wasOpen) this.clock.setTimeout(() => h.onClose(1005, ''), 0);
            };
            s.isOpen = () => s.open;
            s.doOpen = () => { s.open = true; h.onOpen(); };
            s.recv = (obj) => h.onMessage(JSON.stringify(obj));
            s.drop = (code = 1006) => { s.open = false; s.closed = true; h.onClose(code, ''); };
            s.take = (fid) => { const i = s.sent.findIndex(m => m.FID === fid); return i < 0 ? null : s.sent.splice(i, 1)[0]; };
            this.all.push(s);
            return s;
        };
    }
}

class FakeStorage {
    constructor(init = {}) { this.data = { ...init }; this.broken = false; }
    get(k) { return k in this.data ? this.data[k] : null; }
    set(k, v) {
        if (this.broken) throw new Error('QuotaExceededError');
        this.data[k] = String(v);
    }
}

const { TerminalSession } = require('../../../main/flash_data/terminal/session.js');

/* Сеанс с подделками; connect() — подключиться и пройти подтверждения прибора */
function makeSession({ storage = {}, ui } = {}) {
    const clock = new FakeClock(), view = new FakeView(ui), sockets = new FakeSockets(clock);
    const store = new FakeStorage(storage), logs = [];
    let r = 0.1;
    const s = new TerminalSession({ view, openSocket: sockets.factory(), timers: clock.api(),
                                    storage: store, random: () => (r = (r + 0.137) % 1),
                                    log: { warn: (...a) => logs.push(a.join(' ')) } });
    s.loadSettings();
    const connect = (cnf = { BR: 115200, WL: 1, PAR: 0, SB: 1, MODE: 0, IDLE_CH: 4 }) => {
        s.toggleConnect('ws://gw/api');
        const sock = sockets.last;
        sock.doOpen();
        const port = s.port;
        const apply = sock.take(`uart${port}.config`), rx = sock.take(`uart${port}.rx`),
              sub = sock.take(`uart${port}.config`);
        sock.recv({ FID: `uart${port}.config`, SID: '0x1', ARG: cnf });
        sock.recv({ FID: `uart${port}.rx`, SID: '0x2', STA: '0x00000001' });
        return { sock, apply, rx, sub };
    };
    return { s, clock, view, sockets, connect, store, logs };
}

module.exports = { FakeClock, FakeView, FakeSockets, FakeStorage, makeSession };
