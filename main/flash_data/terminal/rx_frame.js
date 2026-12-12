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

if (typeof module !== 'undefined') module.exports = { RxFrame };   // для тестов в node
