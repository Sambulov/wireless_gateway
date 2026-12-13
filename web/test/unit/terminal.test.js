/* Логика терминала без браузера: node --test web/test/unit */
const test = require('node:test');
const assert = require('node:assert/strict');

const { UartSettings } = require('../../../main/flash_data/terminal/uart_settings.js');
const { RxFrame } = require('../../../main/flash_data/terminal/rx_frame.js');
const { TxQueue } = require('../../../main/flash_data/terminal/tx_queue.js');
const { makeSession } = require('./terminal_fakes.js');

const b64 = (s) => Buffer.from(s, 'utf8').toString('base64');
const unb64 = (s) => Buffer.from(s, 'base64').toString('utf8');

// ── UartSettings ─────────────────────────────────────────────────────────────

test('WL: список — числом бит, прибор — кодом', () => {
    assert.deepEqual(UartSettings.asDevice({ BR: 9600, WL: 8, PAR: 0, SB: 1, MODE: 0 }),
                     { BR: 9600, WL: 1, PAR: 0, SB: 1, MODE: 0 });
    assert.equal(UartSettings.asDevice({ WL: 7 }).WL, 0);
    assert.equal(UartSettings.asUi({ WL: 1 }).WL, 8);
    assert.equal(UartSettings.asUi({ WL: 0 }).WL, 7);
});

test('same: сравнение в виде прибора, IDLE_CH не важен', () => {
    const a = { BR: 115200, WL: 1, PAR: 0, SB: 1, MODE: 0 };
    assert.ok(UartSettings.same(a, { ...a, IDLE_CH: 4 }));
    assert.ok(!UartSettings.same(a, { ...a, BR: 9600 }));
    assert.ok(!UartSettings.same(null, a));
});

test('format: 8N1, 7E2, 1.5 стоп-бита, режимы', () => {
    assert.equal(UartSettings.format({ BR: 115200, WL: 1, PAR: 0, SB: 1, MODE: 0 }), '115200 бод, 8N1, дуплекс');
    assert.equal(UartSettings.format({ BR: 9600, WL: 7, PAR: 2, SB: 2, MODE: 1 }), '9600 бод, 7E2, полудуплекс');
    assert.equal(UartSettings.format({ BR: 1200, WL: 8, PAR: 1, SB: 3, MODE: 2 }), '1200 бод, 8O1.5, однопроводный');
});

test('format: значения не тех типов — «?», а не «[object Object]» или «undefined»', () => {
    assert.equal(UartSettings.format({ BR: 115200, WL: 1, PAR: 2, SB: {}, MODE: 2 }),
                 '115200 бод, 8E?, однопроводный');
    assert.equal(UartSettings.format({ BR: [9600], WL: 1, PAR: 0, SB: '1', MODE: 0 }),
                 '? бод, 8N?, дуплекс');
    assert.equal(UartSettings.format({}), '? бод, ???, режим ?');
});

/* Классы значений по каждому полю (остальные поля допустимые):
 * граница, за пределами, другой тип, внутри диапазона. */
const OK = { BR: 9600, WL: 8, PAR: 0, SB: 1, MODE: 0 };
const FIELD_CASES = [
    // поле, значение, класс, что в format
    ['BR', 1, 'граница', '1 бод, 8N1, дуплекс'],
    ['BR', Number.MAX_SAFE_INTEGER, 'граница', `${Number.MAX_SAFE_INTEGER} бод, 8N1, дуплекс`],
    ['BR', 0, 'за пределами', '? бод, 8N1, дуплекс'],
    ['BR', -9600, 'за пределами', '? бод, 8N1, дуплекс'],
    ['BR', '9600', 'другой тип', '? бод, 8N1, дуплекс'],
    ['BR', null, 'другой тип', '? бод, 8N1, дуплекс'],
    ['BR', 9600.5, 'другой тип', '? бод, 8N1, дуплекс'],
    ['BR', NaN, 'другой тип', '? бод, 8N1, дуплекс'],
    ['BR', 115200, 'внутри', '115200 бод, 8N1, дуплекс'],
    ['WL', 0, 'граница', '9600 бод, 7N1, дуплекс'],
    ['WL', 1, 'граница', '9600 бод, 8N1, дуплекс'],
    ['WL', 7, 'граница', '9600 бод, 7N1, дуплекс'],
    ['WL', 2, 'за пределами', '9600 бод, ?N1, дуплекс'],
    ['WL', 9, 'за пределами', '9600 бод, ?N1, дуплекс'],
    ['WL', -1, 'за пределами', '9600 бод, ?N1, дуплекс'],
    ['WL', '8', 'другой тип', '9600 бод, ?N1, дуплекс'],
    ['WL', undefined, 'другой тип', '9600 бод, ?N1, дуплекс'],
    ['PAR', 0, 'граница', '9600 бод, 8N1, дуплекс'],
    ['PAR', 2, 'граница', '9600 бод, 8E1, дуплекс'],
    ['PAR', -1, 'за пределами', '9600 бод, 8?1, дуплекс'],
    ['PAR', 3, 'за пределами', '9600 бод, 8?1, дуплекс'],
    ['PAR', '1', 'другой тип', '9600 бод, 8?1, дуплекс'],
    ['PAR', 1.5, 'другой тип', '9600 бод, 8?1, дуплекс'],
    ['PAR', true, 'другой тип', '9600 бод, 8?1, дуплекс'],
    ['PAR', 1, 'внутри', '9600 бод, 8O1, дуплекс'],
    ['SB', 1, 'граница', '9600 бод, 8N1, дуплекс'],
    ['SB', 3, 'граница', '9600 бод, 8N1.5, дуплекс'],
    ['SB', 0, 'за пределами', '9600 бод, 8N?, дуплекс'],
    ['SB', 4, 'за пределами', '9600 бод, 8N?, дуплекс'],
    ['SB', 9, 'за пределами', '9600 бод, 8N?, дуплекс'],
    ['SB', '2', 'другой тип', '9600 бод, 8N?, дуплекс'],
    ['SB', 1.5, 'другой тип', '9600 бод, 8N?, дуплекс'],
    ['SB', 2, 'внутри', '9600 бод, 8N2, дуплекс'],
    ['MODE', 0, 'граница', '9600 бод, 8N1, дуплекс'],
    ['MODE', 2, 'граница', '9600 бод, 8N1, однопроводный'],
    ['MODE', -1, 'за пределами', '9600 бод, 8N1, режим ?'],
    ['MODE', 3, 'за пределами', '9600 бод, 8N1, режим ?'],
    ['MODE', '1', 'другой тип', '9600 бод, 8N1, режим ?'],
    ['MODE', null, 'другой тип', '9600 бод, 8N1, режим ?'],
    ['MODE', 1, 'внутри', '9600 бод, 8N1, полудуплекс'],
];

test('format и valid: по каждому полю — граница, за пределами, другой тип, внутри', () => {
    for (const [field, value, kind, text] of FIELD_CASES) {
        const cfg = { ...OK, [field]: value };
        const what = `${field}=${String(value)} (${kind})`;
        assert.equal(UartSettings.format(cfg), text, what);
        const ok = kind === 'граница' || kind === 'внутри';
        assert.equal(UartSettings.valid(cfg), ok, what);
    }
    assert.equal(UartSettings.valid(null), false);
    assert.equal(UartSettings.valid([]), false);
});

test('asDevice/asUi: WL вне 0/1/7/8 или не числом — нет значения, а не «7 бит»', () => {
    for (const wl of [2, 9, '8', null]) {
        assert.equal(UartSettings.asDevice({ ...OK, WL: wl }).WL, undefined, String(wl));
        assert.equal(UartSettings.asUi({ ...OK, WL: wl }).WL, undefined, String(wl));
    }
    const dev = UartSettings.asDevice(OK);
    assert.ok(!UartSettings.same(dev, UartSettings.asDevice({ ...OK, WL: 9 })));
});

test('same: BR строкой — другие настройки, а не те же', () => {
    const dev = UartSettings.asDevice(OK);
    assert.ok(!UartSettings.same(dev, { ...dev, BR: '9600' }));
});

// ── RxFrame ──────────────────────────────────────────────────────────────────

test('RX: разделители # и ~ выбрасываются, пустые куски — тоже', () => {
    assert.deepEqual(RxFrame.chunks({ RX: `${b64('ab')}#${b64('c')}~~${b64('d')}#` }), [b64('ab'), b64('c'), b64('d')]);
    assert.deepEqual(RxFrame.chunks(b64('old')), [b64('old')]);          // старая форма — строка
    assert.deepEqual(RxFrame.chunks({ RX: '~' }), []);                   // только метка потери
    assert.deepEqual(RxFrame.chunks({}), []);
});

test('RX: граница — пустая строка и кадр в 2048 байт; другой тип — пусто, без исключения', () => {
    assert.deepEqual(RxFrame.chunks({ RX: '' }), []);
    assert.deepEqual(RxFrame.chunks(''), []);
    const big = Buffer.alloc(2048, 0x41).toString('base64');
    assert.deepEqual(RxFrame.chunks({ RX: `${big}#` }), [big]);
    assert.equal(RxFrame.decode(big).length, 2048);
    assert.equal(RxFrame.decode(''), '');
    for (const arg of [null, undefined, 5, [], { RX: null }, { RX: 0 }]) {
        assert.deepEqual(RxFrame.chunks(arg), [], JSON.stringify(arg));
    }
});

test('RX: decode — UTF-8', () => {
    assert.equal(RxFrame.decode(b64('привет')), 'привет');
    assert.throws(() => RxFrame.decode('!!!'));
});

// ── TxQueue ──────────────────────────────────────────────────────────────────

test('TX: одна порция в полёте, недопринятое досылается', () => {
    const q = new TxQueue(4);
    q.push([1, 2, 3, 4, 5, 6]);
    const p1 = q.take();
    assert.deepEqual([...Buffer.from(p1.b64, 'base64')], [1, 2, 3, 4]);
    assert.equal(q.take(), null);                       // ждём ответа
    assert.equal(q.ack(0), 'retry');                    // не принял — ничего не теряем
    assert.deepEqual([...Buffer.from(q.take().b64, 'base64')], [1, 2, 3, 4]);
    assert.equal(q.ack(3), 'more');                     // принял три
    assert.deepEqual([...Buffer.from(q.take().b64, 'base64')], [4, 5, 6]);
    assert.equal(q.ack(3), 'idle');
    assert.equal(q.ack(1), 'ignored');                  // ничего не ждали
});

test('TX: SID растёт, fail возвращает порцию, written больше порции не съедает лишнего', () => {
    const q = new TxQueue(2);
    q.push([1, 2, 3]);
    const a = q.take(); q.fail();
    const b = q.take();
    assert.equal(b.sid, a.sid + 1);
    assert.equal(q.ack(99), 'more');
    assert.deepEqual([...Buffer.from(q.take().b64, 'base64')], [3]);
});

test('TX: written — граница 0 и полная порция, за пределами и другой тип — «не принял»', () => {
    const cases = [
        // written, класс, ответ очереди, сколько байт осталось
        [0, 'граница', 'retry', 3],
        [2, 'граница (вся порция)', 'more', 1],
        [1, 'внутри', 'more', 2],
        [-1, 'за пределами', 'retry', 3],
        [5, 'за пределами (больше порции)', 'more', 1],
        ['1', 'другой тип', 'retry', 3],
        [1.5, 'другой тип', 'retry', 3],
        [null, 'другой тип', 'retry', 3],
        [undefined, 'другой тип', 'retry', 3],
        [NaN, 'другой тип', 'retry', 3],
    ];
    for (const [written, kind, answer, left] of cases) {
        const q = new TxQueue(2);
        q.push([1, 2, 3]);
        q.take();
        const what = `written=${String(written)} (${kind})`;
        assert.equal(q.ack(written), answer, what);
        assert.equal(q.queue.length, left, what);
    }
});

test('TX: пустой push — нечего отправлять', () => {
    const q = new TxQueue(2);
    q.push([]);
    assert.equal(q.take(), null);
});

// ── TerminalSession ──────────────────────────────────────────────────────────

test('подключение: применить настройки из списков, затем подписки', () => {
    const { connect, view } = makeSession();
    const { apply, rx, sub } = connect();
    assert.deepEqual(apply.ARG, { BR: 115200, WL: 8, PAR: 0, SB: 1, MODE: 0 });
    assert.deepEqual(rx.ARG, { RDL: 200 });
    assert.equal(sub.FID, 'uart2.config');
    assert.equal(view.connected, true);
    assert.equal(view.enabled, false);
    assert.deepEqual(view.state, { text: 'подключено', cls: 'ok', channel: 'uart2' });
});

test('до подтверждения приёма — «подключаемся…», а кнопка уже прерывает попытку', () => {
    const { s, sockets, view } = makeSession();
    s.toggleConnect('ws://gw/api');
    assert.equal(view.state.text, 'подключаемся…');
    assert.equal(view.connected, true);
    sockets.last.doOpen();                          // сокет открыт, EXECUTING на rx нет
    assert.equal(view.state.text, 'подключаемся…');
    assert.equal(view.connected, true);
    s.toggleConnect('ws://gw/api');
    assert.equal(view.state.text, 'отключено пользователем');
    assert.equal(view.connected, false);
});

test('без сохранённых настроек — 115200, а не первый пункт списка', () => {
    const { view } = makeSession({ ui: { BR: 1200, WL: 8, PAR: 0, SB: 1, MODE: 0 } });
    assert.equal(view.ui.BR, 115200);
});

test('сохранённый uart0 восстанавливается (ноль — не «ложь»)', () => {
    const { s, view } = makeSession({ storage: { termSettings: JSON.stringify({ br: 9600, port: 0 }) } });
    assert.equal(s.port, 0);
    assert.equal(view.port, 0);
    assert.equal(view.ui.BR, 9600);
    assert.equal(s.fid('rx'), 'uart0.rx');
});

test('selectPort: границы 0 и 2, внутри 1; за пределами и другой тип — uart2', () => {
    const { s } = makeSession();
    const cases = [['0', 0], ['2', 2], ['1', 1], ['3', 2], ['-1', 2], ['99', 2],
                   ['x', 2], ['', 2], [null, 2], [undefined, 2]];
    for (const [value, port] of cases) {
        s.selectPort(value);
        assert.equal(s.port, port, String(value));
    }
});

test('сохранённые настройки: порт вне списка, не числом и битый JSON — uart2 и умолчания', () => {
    for (const [saved, port] of [[JSON.stringify({ port: 7 }), 2], [JSON.stringify({ port: -1 }), 2],
                                 [JSON.stringify({ port: 'x' }), 2], [JSON.stringify({ port: 1 }), 1]]) {
        const { s } = makeSession({ storage: { termSettings: saved } });
        assert.equal(s.port, port, saved);
    }
    const { s, view } = makeSession({ storage: { termSettings: '{oops' } });
    assert.equal(s.port, 2);
    assert.equal(view.ui.BR, 115200);
});

test('приём до подтверждения подписки не пишется на экран', () => {
    const { s, sockets, view } = makeSession();
    s.toggleConnect('ws://gw/api');
    sockets.last.doOpen();
    sockets.last.recv({ FID: 'uart2.rx', SID: '0x2', ARG: { RX: b64('early') } });
    sockets.last.recv({ FID: 'uart2.rx', SID: '0x2', STA: '0x00000001' });
    sockets.last.recv({ FID: 'uart2.rx', SID: '0x2', ARG: { RX: b64('late') } });
    assert.equal(view.screen, 'late');
});

test('чужой FID и битый JSON не ломают сеанс', () => {
    const { connect, s, view } = makeSession();
    const { sock } = connect();
    sock.recv({ FID: 'uart1.rx', SID: '0x9', ARG: { RX: b64('other') } });
    s.handleMessage('{oops');
    assert.equal(view.screen, '');
    assert.equal(s.isConnected, true);
});

test('местное эхо: Enter — перевод строки, Backspace — стирание, управляющие — нет', () => {
    const { connect, s, view } = makeSession();
    connect();
    s.handleUserInput('a\rb\x7f\x03');
    assert.equal(view.screen, 'a\r\nb\b \b');
    s.toggleEcho();
    s.handleUserInput('z');
    assert.equal(view.screen, 'a\r\nb\b \b');
});

test('передача: досылка непринятого, повтор через 20 мс', () => {
    const { connect, s, clock } = makeSession();
    const { sock } = connect();
    s.handleUserInput('ab');
    const tx1 = sock.take('uart2.tx');
    assert.equal(unb64(tx1.ARG), 'ab');
    sock.recv({ FID: 'uart2.tx', SID: '0x1', ARG: { written: 0 } });
    assert.equal(sock.take('uart2.tx'), null);          // не сразу
    clock.advance(20);
    const tx2 = sock.take('uart2.tx');
    assert.equal(unb64(tx2.ARG), 'ab');
    sock.recv({ FID: 'uart2.tx', SID: '0x2', ARG: { written: 1 } });
    clock.advance(0);
    assert.equal(unb64(sock.take('uart2.tx').ARG), 'b');
});

test('передача: при обрыве очередь сбрасывается', () => {
    const { connect, s } = makeSession();
    const { sock } = connect();
    s.handleUserInput('abc');
    sock.drop(1006);
    assert.equal(s.tx.queue.length, 0);
    assert.equal(s.tx.pending, null);
});

test('настройки: поправка прибора в первые 3 с — своя, позже — чужая и конец сеанса', () => {
    const { connect, s, clock, view } = makeSession();
    const { sock } = connect({ BR: 57600, WL: 1, PAR: 0, SB: 1, MODE: 0 });
    assert.equal(s.isConnected, true);
    assert.equal(view.cfgState, '57600 бод, 8N1, дуплекс');

    clock.advance(3500);
    sock.recv({ FID: 'uart2.config', SID: '0x3', ARG: { BR: 9600, WL: 1, PAR: 2, SB: 1, MODE: 0 } });
    assert.equal(s.isConnected, false);
    assert.deepEqual(view.state.text, 'настройки порта изменены (9600 бод, 8E1, дуплекс)');
    assert.equal(view.ui.BR, 9600);
    assert.equal(view.ui.PAR, 2);
    const un = sock.sent.filter(m => !('ARG' in m)).map(m => m.FID);
    assert.deepEqual(un, ['uart2.rx', 'uart2.config']);  // отписки — повтором SID без ARG
});

test('настройки не того типа в сеансе — «?» в статусе, списки и сеанс не трогаются', () => {
    const { connect, s, clock, view } = makeSession();
    const { sock } = connect({ BR: 9600, WL: 1, PAR: 0, SB: 1, MODE: 0 });
    clock.advance(3500);                            // окно 3 с прошло: чужая смена разорвала бы сеанс
    for (const arg of [{ BR: '9600', WL: 1, PAR: 0, SB: 1, MODE: 0 },
                       { BR: 9600, WL: 1, PAR: 0, SB: 9, MODE: 0 },
                       { BR: null, WL: 1, PAR: 0, SB: 1, MODE: 0 }]) {
        sock.recv({ FID: 'uart2.config', ARG: arg });
        assert.equal(s.isConnected, true, JSON.stringify(arg));
        assert.match(view.cfgState, /\?/, JSON.stringify(arg));
    }
    assert.equal(view.ui.BR, 9600);
    assert.equal(view.ui.SB, 1);
});

test('настройки без сеанса — только показать', () => {
    const { s, view } = makeSession();
    s.handleConfig({ BR: 4800, WL: 0, PAR: 0, SB: 2, MODE: 0 });
    assert.equal(view.ui.BR, 4800);
    assert.equal(view.ui.WL, 7);
    assert.equal(view.cfgState, '4800 бод, 7N2, дуплекс');
});

test('обрыв: 1006 — «связь пропала», код прибора — «закрыто прибором», и переподключение', () => {
    let m = makeSession(); m.connect().sock.drop(1006);
    assert.equal(m.view.state.text, 'отключено: связь пропала (сон ПК/сеть), переподключаюсь');
    m = makeSession(); m.connect().sock.drop(1001);
    assert.equal(m.view.state.text, 'отключено: закрыто прибором (код 1001), переподключаюсь');
});

test('отказ подписки на приём — в подвале, переподписка через 3 с', () => {
    const { s, sockets, clock, view } = makeSession();
    s.toggleConnect('ws://gw/api');
    sockets.last.doOpen();
    sockets.last.take('uart2.rx');
    for (const [sta, text] of [['0x80000003', 'приём не подписан (STA 0x80000003), повторяю'],
                               [1, 'приём не подписан (STA ?), повторяю'],
                               [{}, 'приём не подписан (STA ?), повторяю']]) {
        sockets.last.recv({ FID: 'uart2.rx', SID: '0x2', STA: sta });
        assert.deepEqual(view.state, { text, cls: 'err', channel: 'uart2' });
    }
    assert.equal(s.isRegistered, false);
    clock.advance(3000);
    assert.ok(sockets.last.take('uart2.rx'));
});

test('переподписка на приём через 3 с, если подтверждения нет', () => {
    const { s, sockets, clock } = makeSession();
    s.toggleConnect('ws://gw/api');
    sockets.last.doOpen();
    sockets.last.take('uart2.rx');
    clock.advance(3000);
    assert.ok(sockets.last.take('uart2.rx'));
});

test('переподключение по online: пауза растёт 1 с, затем 2 с', () => {
    const { connect, s, sockets, clock } = makeSession();
    connect();
    s.onOnline();                                       // связь пропала — переподключаемся
    assert.equal(sockets.all.length, 1);
    clock.advance(1000);
    assert.equal(sockets.all.length, 2);                // неудачно: не открылось
    s.onOnline();
    clock.advance(1999); assert.equal(sockets.all.length, 2);
    clock.advance(1);    assert.equal(sockets.all.length, 3);
});

test('отключение пользователем: отписки повтором SID без ARG, повторно не подключаемся', () => {
    const { connect, s, view, clock, sockets } = makeSession();
    const { sock, rx, sub } = connect();
    s.toggleConnect('ws://gw/api');
    assert.deepEqual(sock.sent.slice(-2), [{ FID: 'uart2.rx', SID: rx.SID }, { FID: 'uart2.config', SID: sub.SID }]);
    assert.equal(view.state.text, 'отключено пользователем');
    assert.equal(view.enabled, true);
    clock.advance(30000);
    assert.equal(sockets.all.length, 1);
    assert.equal(view.state.text, 'отключено пользователем');   // onClose(1005) причину не затёр
});

test('вкладка снова видна: мёртвый сокет — переподключиться, живой — нет', () => {
    let m = makeSession();
    m.connect();
    m.s.onVisible();
    m.clock.advance(5000);
    assert.equal(m.sockets.all.length, 1);                      // жив — не трогаем
    m = makeSession();
    m.connect();
    Object.assign(m.sockets.last, { open: false, closed: true });  // закрыт, пока вкладка спала
    m.s.onVisible();
    m.clock.advance(1000);
    assert.equal(m.sockets.all.length, 2);
    m = makeSession();
    m.s.onVisible();                                            // не просили подключаться
    m.clock.advance(5000);
    assert.equal(m.sockets.all.length, 0);
});

test('сбой отправки: порция остаётся в очереди, в подвале «ошибка отправки»', () => {
    const { connect, s, view } = makeSession();
    const { sock } = connect();
    const send = sock.send;
    sock.send = () => { throw new Error('boom'); };
    s.handleUserInput('a');
    assert.equal(view.state.text, 'ошибка отправки');
    sock.send = send;
    s.pumpTx();
    assert.equal(unb64(sock.take('uart2.tx').ARG), 'a');
});

test('хранилище недоступно (приватный режим): эхо переключается, сеанс идёт', () => {
    const { connect, s, view, store } = makeSession();
    store.broken = true;
    s.toggleEcho();
    assert.equal(view.echo, false);
    const { apply } = connect();                                // saveSettings не роняет
    assert.ok(apply);
    assert.equal(s.isConnected, true);
});

test('обрыв сеанса пишется в консоль, своё отключение — нет', () => {
    let m = makeSession();
    m.connect().sock.drop(1006);
    assert.deepEqual(m.logs, ['WebSocket закрыт: 1006 ']);
    m = makeSession();
    m.connect();
    m.s.toggleConnect('ws://gw/api');
    m.clock.advance(10);
    assert.deepEqual(m.logs, []);
});

test('ввод: пустой — ничего не уходит, кириллица — байтами UTF-8', () => {
    const { connect, s } = makeSession();
    const { sock } = connect();
    s.handleUserInput('');
    assert.equal(sock.take('uart2.tx'), null);
    s.handleUserInput('яz');
    assert.deepEqual([...Buffer.from(sock.take('uart2.tx').ARG, 'base64')], [0xd1, 0x8f, 0x7a]);
});

test('длинная вставка (200 КБ) не падает и уходит порциями по 512', () => {
    const { connect, s } = makeSession();
    const { sock } = connect();
    s.toggleEcho();
    s.handleUserInput('x'.repeat(200000));
    assert.equal(Buffer.from(sock.take('uart2.tx').ARG, 'base64').length, 512);
});

test('признак жизни — sys.info раз в 20 с', () => {
    const { connect, clock } = makeSession();
    const { sock } = connect();
    clock.advance(20000);
    const ka = sock.take('sys.info');
    assert.ok(ka && !('ARG' in ka));
});

test('после обрыва сеанс возвращается сам через 1 с', () => {
    const { connect, sockets, clock } = makeSession();
    connect().sock.drop(1006);
    clock.advance(1500);
    assert.equal(sockets.all.length, 2);
});

test('молчащая связь: нет ответа sys.info за 5 с — переподключение', () => {
    const { connect, sockets, clock, view } = makeSession();
    connect();
    clock.advance(25000);
    assert.equal(view.state.text, 'связь не отвечает, переподключаюсь');
    clock.advance(1000);
    assert.equal(sockets.all.length, 2);
});

test('ответ sys.info держит сеанс', () => {
    const { connect, s, sockets, clock } = makeSession();
    const { sock } = connect();
    for (let i = 0; i < 3; i++) {
        clock.advance(20000);
        const ka = sock.take('sys.info');
        sock.recv({ FID: 'sys.info', SID: '0x' + ka.SID.toString(16), ARG: { STA: '0x00000000' } });
    }
    clock.advance(10000);
    assert.equal(sockets.all.length, 1);
    assert.equal(s.isConnected, true);
});

test('подписка на настройки — кадр без ARG (как ждёт прошивка)', () => {
    const { connect } = makeSession();
    const { sub } = connect();
    assert.ok(!('ARG' in sub));
});

test('второй обрыв после восстановления виден в подвале (флаг не залипает)', () => {
    const { connect, s, sockets, clock, view } = makeSession();
    connect().sock.drop(1006);
    s.onOnline();
    clock.advance(1000);
    sockets.last.doOpen();
    sockets.last.drop(1006);
    assert.equal(view.state.text, 'отключено: связь пропала (сон ПК/сеть), переподключаюсь');
    assert.equal(s.isConnected, false);
});

test('закрытие брошенного сокета не трогает новый сеанс', () => {
    const { connect, s, sockets, clock } = makeSession();
    const { sock: old } = connect();
    s.onOnline();                                    // переподключение: старый сокет брошен
    clock.advance(1000);
    sockets.last.doOpen();
    old.h.onClose(1006, '');                         // запоздалое закрытие старого
    old.h.onMessage(JSON.stringify({ FID: 'uart2.rx', ARG: { RX: b64('old') } }));
    assert.equal(s.isConnected, true);
    assert.equal(s.socket, sockets.last);
});

test('первая неудачная попытка пользователя — не повторяется сама', () => {
    const { s, sockets, clock, view } = makeSession();
    s.toggleConnect('ws://gw/api');
    sockets.last.drop(1006);                         // не открылся
    assert.equal(view.state.text, 'отключено');
    clock.advance(60000);
    assert.equal(sockets.all.length, 1);
});

test('неудачные переподключения — пауза 1, 2, 5 с, после открытия снова 1 с', () => {
    const { connect, sockets, clock } = makeSession();
    connect().sock.drop(1006);
    clock.advance(1000);  sockets.last.drop(1006);   // попытка 1 не удалась
    clock.advance(1999);  assert.equal(sockets.all.length, 2);
    clock.advance(1);     assert.equal(sockets.all.length, 3);
    sockets.last.drop(1006);                         // попытка 2 не удалась
    clock.advance(4999);  assert.equal(sockets.all.length, 3);
    clock.advance(1);     assert.equal(sockets.all.length, 4);
    sockets.last.doOpen();
    sockets.last.recv({ FID: 'uart2.rx', SID: '0x9', STA: '0x00000001' });
    sockets.last.drop(1006);
    clock.advance(1000);  assert.equal(sockets.all.length, 5);
});

test('прибор принимает и сразу закрывает — пауза всё равно растёт', () => {
    const { connect, sockets, clock } = makeSession();
    connect().sock.drop(1006);
    clock.advance(1000);
    sockets.last.doOpen(); sockets.last.drop(1006);  // открылся, подписку не подтвердил
    clock.advance(1999);  assert.equal(sockets.all.length, 2);
    clock.advance(1);     assert.equal(sockets.all.length, 3);
});

test('пока ждём переподключения, кнопка — «отключиться» и останавливает повторы', () => {
    const { connect, s, sockets, clock, view } = makeSession();
    connect().sock.drop(1006);
    assert.equal(view.connected, true);
    s.toggleConnect('ws://gw/api');
    assert.equal(view.state.text, 'отключено пользователем');
    assert.equal(view.connected, false);
    clock.advance(60000);
    assert.equal(sockets.all.length, 1);
});

test('остановка во время попытки переподключения закрывает её и не повторяет', () => {
    const { connect, s, sockets, clock } = makeSession();
    connect().sock.drop(1006);
    clock.advance(1000);                             // попытка 2 подключается
    const attempt = sockets.last;
    s.toggleConnect('ws://gw/api');
    assert.equal(attempt.closed, true);
    clock.advance(60000);
    assert.equal(sockets.all.length, 2);
});

test('повторный клик во время подключения не открывает второй сокет', () => {
    const { s, sockets } = makeSession();
    s.toggleConnect('ws://gw/api');
    s.toggleConnect('ws://gw/api');
    assert.equal(sockets.all.length, 1);
    assert.equal(sockets.last.closed, true);
});

test('после отключения пользователем признак жизни не срабатывает', () => {
    const { connect, s, sockets, clock } = makeSession();
    connect();
    clock.advance(20000);                            // sys.info ушёл, ответа ждём
    s.toggleConnect('ws://gw/api');
    clock.advance(60000);
    assert.equal(sockets.all.length, 1);
    assert.equal(s.wantConnected, false);
});

test('недособранный символ старого сеанса не попадает в новый', () => {
    const { connect, s, view } = makeSession();
    const { sock } = connect();
    const bytes = Buffer.from('ж', 'utf8');
    sock.recv({ FID: 'uart2.rx', ARG: { RX: bytes.subarray(0, 1).toString('base64') } });
    s.toggleConnect('ws://gw/api');
    const { sock: next } = connect();
    view.screen = '';
    next.recv({ FID: 'uart2.rx', ARG: { RX: b64('ok') } });
    assert.equal(view.screen, 'ok');
});

test('символ UTF-8, разрезанный между кадрами, собирается', () => {
    const { connect, view } = makeSession();
    const { sock } = connect();
    const bytes = Buffer.from('я', 'utf8');             // d1 8f
    sock.recv({ FID: 'uart2.rx', SID: '0x2', ARG: { RX: bytes.subarray(0, 1).toString('base64') } });
    sock.recv({ FID: 'uart2.rx', SID: '0x2', ARG: { RX: bytes.subarray(1).toString('base64') } });
    assert.equal(view.screen, 'я');
});

// ── адрес шлюза ──────────────────────────────────────────────────────────────

const { gatewayUrl } = require('../../../main/flash_data/terminal/gateway_url.js');

test('шлюз: прибор — порт 81, QEMU (страница на 8080) — 8081', () => {
    assert.equal(gatewayUrl({ hostname: '192.168.4.1', port: '', search: '' }), 'ws://192.168.4.1:81/api');
    assert.equal(gatewayUrl({ hostname: 'localhost', port: '8080', search: '' }), 'ws://localhost:8081/api');
});

test('шлюз: ?gw — только тот же хост или loopback', () => {
    const loc = (search, hostname = '192.168.4.1') => ({ hostname, port: '', search });
    assert.equal(gatewayUrl(loc('?gw=ws://192.168.4.1:9000/api')), 'ws://192.168.4.1:9000/api');
    assert.equal(gatewayUrl(loc('?gw=ws://127.0.0.1:9000/api')), 'ws://127.0.0.1:9000/api');
    assert.equal(gatewayUrl(loc('?gw=ws://evil.example/api')), 'ws://192.168.4.1:81/api');
    assert.equal(gatewayUrl(loc('?gw=http://192.168.4.1/api')), 'ws://192.168.4.1:81/api');   // не ws
    assert.equal(gatewayUrl(loc('?gw=мусор')), 'ws://192.168.4.1:81/api');
    assert.equal(gatewayUrl(loc('?gw=')), 'ws://192.168.4.1:81/api');
});
