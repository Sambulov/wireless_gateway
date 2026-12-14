/* Адрес шлюза (main/flash_data/gateway_url.js) — общий для всех страниц: node --test web/test/unit */

const test = require('node:test');
const assert = require('node:assert/strict');
const { gatewayUrl } = require('../../../main/flash_data/gateway_url.js');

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
