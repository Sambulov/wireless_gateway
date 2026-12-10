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
