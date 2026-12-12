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
        const stop = (cfg.SB === 3) ? '1.5' : Number.isInteger(cfg.SB) ? String(cfg.SB) : '?';
        /* Режимы: 0 — дуплекс, 1 — полудуплекс, 2 — однопроводный. */
        const mode = ['дуплекс', 'полудуплекс', 'однопроводный'][cfg.MODE] || 'дуплекс';
        const br = Number.isInteger(cfg.BR) ? cfg.BR : '?';
        return `${br} бод, ${bits}${par}${stop}, ${mode}`;
    }

    return { asDevice, asUi, same, format };
})();

if (typeof module !== 'undefined') module.exports = { UartSettings };   // для тестов в node
