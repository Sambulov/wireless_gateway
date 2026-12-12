/* Главная: какие страницы есть на приборе — из файловой системы, без списка в коде.
 *
 * Страница — файл *.html в корне (кроме самой главной) или каталог с
 * index.html. Название — её <title>, нет его — имя файла. Новая страница
 * появляется на главной сама: достаточно положить файл с <title>.
 *
 * Список файлов даёт sys.files, текст страницы — HTTP; оба передаются
 * снаружи (api), чтобы логику можно было проверить в node:
 *   api.files(path) → Promise<FILES из ответа sys.files>
 *   api.text(url)   → Promise<string> (текст страницы; ошибка — отказ)
 *   api.exists(url) → Promise<bool>  (есть ли адрес, для вшитой /config) */
const Home = (() => {
    const CONFIG_PAGE = { path: '/config', title: 'Настройки шлюза' };

    function entries(files) {
        if (!Array.isArray(files)) return [];
        return files.filter(f => f && typeof f.NAME === 'string' && f.NAME !== ''
                                 && !f.NAME.includes('/') && !f.NAME.startsWith('.'));
    }

    /* FILES корня → страницы-файлы и каталоги, которые надо заглянуть */
    function rootEntries(files) {
        const list = entries(files);
        return {
            pages: list.filter(f => f.DIR !== true && f.NAME.endsWith('.html') && f.NAME !== 'index.html')
                       .map(f => ({ path: '/' + encodeURIComponent(f.NAME), name: f.NAME })),
            dirs: list.filter(f => f.DIR === true).map(f => f.NAME),
        };
    }

    function hasIndex(files) {
        return entries(files).some(f => f.DIR !== true && f.NAME === 'index.html');
    }

    const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', mdash: '—', ndash: '–' };

    function decodeEntities(text) {
        return text.replace(/&(#x[0-9a-f]+|#[0-9]+|[a-z]+);/gi, (all, e) => {
            if (e[0] !== '#') return ENTITIES[e.toLowerCase()] ?? all;
            const code = e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
            return code > 0 && code <= 0x10FFFF ? String.fromCodePoint(code) : all;
        });
    }

    function titleOf(html) {
        const m = /<title[^>]*>([^<]*)<\/title>/i.exec(typeof html === 'string' ? html : '');
        return m ? decodeEntities(m[1]).replace(/\s+/g, ' ').trim() : '';
    }

    async function titled(api, page) {
        let title = '';
        try { title = titleOf(await api.text(page.path)); } catch (e) { /* без названия */ }
        return { path: page.path, title: title || page.name };
    }

    /* → {pages: [{path, title}] по алфавиту, config: {path, title} | null,
     *    error: причина, если список файлов не получен | null} */
    async function collect(api) {
        let root = { pages: [], dirs: [] }, error = null;
        try { root = rootEntries(await api.files('/')); } catch (e) { error = String(e && e.message || e); }
        /* каталоги — разом: молчащий каталог не задерживает остальные */
        const dirPages = await Promise.all(root.dirs.map(async (dir) => {
            let files = [];
            try { files = await api.files('/' + dir); } catch (e) { /* каталог не читается */ }
            return hasIndex(files) ? { path: '/' + encodeURIComponent(dir) + '/', name: dir } : null;
        }));
        const found = [...root.pages, ...dirPages.filter(Boolean)];
        const pages = await Promise.all(found.map(p => titled(api, p)));
        pages.sort((a, b) => a.title.localeCompare(b.title, 'ru'));
        let config = null;
        try { if (await api.exists(CONFIG_PAGE.path)) config = CONFIG_PAGE; } catch (e) { /* нет */ }
        return { pages, config, error };
    }

    return { rootEntries, hasIndex, titleOf, collect };
})();

if (typeof module !== 'undefined') module.exports = { Home };   // для тестов в node
