'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');

const { Home } = require('../../../main/flash_data/home.js');

const file = (NAME, DIR = false) => ({ NAME, SIZE: 1, DIR });

test('корень: страницы — *.html кроме главной, каталоги — на проверку', () => {
    const r = Home.rootEntries([file('index.html'), file('modbus.html'), file('home.js'),
                                file('terminal', true), file('regmaps', true), file('.hidden.html')]);
    assert.deepEqual(r.pages, [{ path: '/modbus.html', name: 'modbus.html' }]);
    assert.deepEqual(r.dirs, ['terminal', 'regmaps']);
});

test('корень: мусор в FILES пропускается', () => {
    const r = Home.rootEntries([null, 5, {}, { NAME: 7 }, file(''), file('a/b.html'), file('x.html', 'да')]);
    assert.deepEqual(r.pages, [{ path: '/x.html', name: 'x.html' }]);
    assert.deepEqual(r.dirs, []);
    assert.deepEqual(Home.rootEntries('не список'), { pages: [], dirs: [] });
});

test('имя с пробелом и решёткой — в адресе закодировано', () => {
    assert.equal(Home.rootEntries([file('мой #1.html')]).pages[0].path, '/' + encodeURIComponent('мой #1.html'));
});

test('title: из <title>, пробелы схлопнуты; нет — пусто', () => {
    assert.equal(Home.titleOf('<head><TITLE lang="ru">\n  Терминал   UART </TITLE>'), 'Терминал UART');
    assert.equal(Home.titleOf('<h1>без title</h1>'), '');
    assert.equal(Home.titleOf(undefined), '');
});

test('title: HTML-сущности раскодированы, неизвестные — как есть', () => {
    assert.equal(Home.titleOf('<title>A &amp; B &mdash; &#1046;&#x416; &foo; &#0;</title>'), 'A & B — ЖЖ &foo; &#0;');
});

function fakeApi({ tree, texts = {}, config = false, fail = {} }) {
    return {
        files: async (path) => { if (fail[path]) throw new Error(fail[path]); return tree[path]; },
        text: async (url) => { if (!(url in texts)) throw new Error('404'); return texts[url]; },
        exists: async (url) => url === '/config' && config,
    };
}

test('collect: файлы и каталоги с index.html, по алфавиту названий, /config — если есть', async () => {
    const api = fakeApi({
        tree: { '/': [file('index.html'), file('modbus.html'), file('innovert.html'),
                      file('terminal', true), file('regmaps', true)],
                '/terminal': [file('index.html'), file('page.js')],
                '/regmaps': [file('a.jsonc')] },
        texts: { '/modbus.html': '<title>Modbus</title>', '/terminal/': '<title>Терминал</title>' },
        config: true,
    });
    const r = await Home.collect(api);
    assert.deepEqual(r.pages, [                                  // русский порядок: кириллица раньше
        { path: '/terminal/', title: 'Терминал' },
        { path: '/innovert.html', title: 'innovert.html' },     // текст не получен — имя файла
        { path: '/modbus.html', title: 'Modbus' },
    ]);
    assert.deepEqual(r.config, { path: '/config', title: 'Настройки шлюза' });
    assert.equal(r.error, null);
});

test('collect: список не получен — ошибка, а /config всё равно проверен', async () => {
    const r = await Home.collect(fakeApi({ tree: {}, fail: { '/': 'шлюз не ответил' }, config: true }));
    assert.deepEqual(r.pages, []);
    assert.equal(r.error, 'шлюз не ответил');
    assert.equal(r.config.path, '/config');
});

test('collect: нечитаемый каталог пропускается, нет /config — null', async () => {
    const r = await Home.collect(fakeApi({
        tree: { '/': [file('a.html'), file('bad', true)] }, fail: { '/bad': 'FS' },
        texts: { '/a.html': '<title>A</title>' } }));
    assert.deepEqual(r.pages, [{ path: '/a.html', title: 'A' }]);
    assert.equal(r.config, null);
});
