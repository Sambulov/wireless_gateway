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
        /* Только целое ≥ 0: остальное — «не принял», порция уйдёт снова. */
        const n = (Number.isInteger(written) && written > 0) ? written : 0;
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

if (typeof module !== 'undefined') module.exports = { TxQueue };   // для тестов в node
