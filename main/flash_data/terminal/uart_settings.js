/* Настройки порта: вид списков страницы ↔ вид прибора (apih_uart.c).
 *
 * Биты данных прибор отдаёт кодом перечисления (1 — восемь, 0 — семь), а в
 * списке стоят сами биты (8 и 7). Без приведения «свои» настройки не совпадали
 * бы с ответом, и страница принимала бы собственное применение за чужое
 * вмешательство. Прибор принимает оба вида. */
const UartSettings = (() => {
    const is8 = wl => wl === 8 || wl === 1;
    const is7 = wl => wl === 7 || wl === 0;
    const oneOf = (v, n) => Number.isInteger(v) && v >= 0 && v < n;

    /* Все поля — известные значения нужного типа. Иначе кадр — не настройки
     * порта, и ни сравнивать, ни ставить в списки его нельзя. */
    function valid(cfg) {
        return !!cfg && Number.isInteger(cfg.BR) && cfg.BR > 0 && (is8(cfg.WL) || is7(cfg.WL))
            && oneOf(cfg.PAR, 3) && (cfg.SB === 1 || cfg.SB === 2 || cfg.SB === 3) && oneOf(cfg.MODE, 3);
    }

    /* Как присылает прибор: WL — кодом */
    function asDevice(cfg) {
        return { BR: cfg.BR, PAR: cfg.PAR, SB: cfg.SB, MODE: cfg.MODE,
                 WL: is8(cfg.WL) ? 1 : is7(cfg.WL) ? 0 : undefined };
    }

    /* Как стоит в списках: WL — числом бит */
    function asUi(cfg) {
        return { BR: cfg.BR, PAR: cfg.PAR, SB: cfg.SB, MODE: cfg.MODE,
                 WL: is8(cfg.WL) ? 8 : is7(cfg.WL) ? 7 : undefined };
    }

    /* Те же настройки порта (оба — в виде прибора) */
    function same(a, b) {
        return !!a && !!b && a.BR === b.BR && a.WL === b.WL && a.PAR === b.PAR
            && a.SB === b.SB && a.MODE === b.MODE;
    }

    /* Строка, как принято у последовательных портов: «115200 бод, 8N1, дуплекс» */
    function format(cfg) {
        const bits = is8(cfg.WL) ? 8 : is7(cfg.WL) ? 7 : '?';
        const par = oneOf(cfg.PAR, 3) ? 'NOE'[cfg.PAR] : '?';
        const stop = { 1: '1', 2: '2', 3: '1.5' }[Number.isInteger(cfg.SB) ? cfg.SB : 0] || '?';
        /* Режимы: 0 — дуплекс, 1 — полудуплекс, 2 — однопроводный. */
        const mode = oneOf(cfg.MODE, 3) ? ['дуплекс', 'полудуплекс', 'однопроводный'][cfg.MODE] : 'режим ?';
        const br = (Number.isInteger(cfg.BR) && cfg.BR > 0) ? cfg.BR : '?';
        return `${br} бод, ${bits}${par}${stop}, ${mode}`;
    }

    return { valid, asDevice, asUi, same, format };
})();

if (typeof module !== 'undefined') module.exports = { UartSettings };   // для тестов в node
