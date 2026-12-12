/* Куда странице открывать WebSocket.
 *
 * ?gw=ws://… — шлюз задан явно (страница на поддельном шлюзе, web/gw).
 * Принимается только тот же хост, что у страницы, или loopback: иначе ссылка
 * http://<прибор>/terminal/?gw=ws://чужой/… уводила бы всё набранное на чужой
 * сервер. Без ?gw: страница на 8080 → WebSocket на 8081 (под QEMU так
 * проброшено), иначе порт 81 (прибор, CONFIG_WEB_SOCKET_SERVER_PORT).
 *
 * loc — {hostname, port, search}, как у window.location. */
function gatewayUrl(loc) {
    const wsPort = (loc.port === '8080') ? 8081 : 81;
    const fallback = `ws://${loc.hostname}:${wsPort}/api`;
    const gw = new URLSearchParams(loc.search).get('gw');
    if (!gw) return fallback;
    try {
        const u = new URL(gw);
        const local = ['127.0.0.1', 'localhost', '[::1]'];
        if ((u.protocol === 'ws:' || u.protocol === 'wss:')
            && (u.hostname === loc.hostname || local.includes(u.hostname)))
            return gw;
    } catch (e) { /* не адрес — остаёмся на приборе */ }
    return fallback;
}

if (typeof module !== 'undefined') module.exports = { gatewayUrl };   // для тестов в node
