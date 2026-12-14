"""Шлюз-посредник между тестирующим кодом и веб-страницей.

Для страницы это прибор: отдаёт статику и обслуживает WebSocket /api протоколом
шлюза. Для теста — пульт:

    async with TestGateway(root) as gw:
        await page.goto(gw.url("terminal/"))       # ?gw=ws://…/api — куда ходить странице
        req = await gw.expect("uart2.config")      # что страница отправила
        await req.respond({"BR": 115200})          # ответ ей
        await gw.push("uart2.rx", {"RX": "aGk="})  # кадр по подписке
        await gw.drop()                            # обрыв связи (для браузера — код 1006)

Запрос, на который есть маршрут (gw.route), обслуживает маршрут — так
подключается фаззинг (gw/fuzz.py). Остальные копятся в очереди и ждут
expect(); на них никто не отвечает, пока тест не ответит сам. Исключение в
маршруте не теряется: оно копится в gw.errors (фикстуры падают на них).
"""
import asyncio
import mimetypes
import pathlib
import time
import urllib.parse

from aiohttp import WSMsgType, web

from . import protocol

mimetypes.add_type("application/json", ".jsonc")


class Conn:
    """Одно WebSocket-соединение страницы."""

    _seq = 0

    def __init__(self, ws, transport):
        Conn._seq += 1
        self.id = Conn._seq
        self.ws = ws
        self.transport = transport
        self.sids = {}              # FID → последний SID, с которым его звала страница
        self.alive = True
        self.closed = asyncio.get_running_loop().create_future()

    async def send(self, fid, sid, arg=None, sta=None):
        """Кадр странице; соединение уже оборвано — кадр пропадает (как у прибора)."""
        if not self.alive or self.ws.closed:
            return
        try:
            await self.ws.send_str(protocol.encode(fid, sid, arg=arg, sta=sta))
        except (ConnectionResetError, RuntimeError):
            self.alive = False

    def __repr__(self):
        return f"<Conn {self.id}>"


class Request:
    """Кадр, который прислала страница."""

    def __init__(self, conn, fid, sid, has_arg, arg, raw):
        self.conn, self.fid, self.sid = conn, fid, sid
        self.has_arg, self.arg, self.raw = has_arg, arg, raw
        self.at = time.monotonic()

    @property
    def is_unsubscribe(self):
        return not self.has_arg

    async def respond(self, arg):
        await self.conn.send(self.fid, self.sid, arg=arg)

    async def status(self, sta):
        await self.conn.send(self.fid, self.sid, sta=sta)

    def __repr__(self):
        return f"<Request {self.fid} sid={self.sid} arg={self.arg!r}{'' if self.has_arg else ' (без ARG)'}>"


class TestGateway:
    __test__ = False                # не тестовый класс для pytest

    def __init__(self, root, host="127.0.0.1", port=0, extra_ports=()):
        self.root = pathlib.Path(root).resolve()
        self.host, self.port, self.extra_ports = host, port, tuple(extra_ports)
        self.routes = []            # [(match, handler)]
        self.history = []           # все запросы по порядку
        self.connections = []       # живые соединения
        self._pending = []          # запросы без маршрута, ещё не взятые expect()
        self._cond = None
        self._runner = None
        self._tasks = set()         # работающие маршруты
        self.errors = []            # исключения маршрутов и on_connect
        self.on_connect = None      # async fn(conn) — при открытии соединения
        self.files = {}             # путь → текст: файлы теста поверх root (карта регистров…)

    # ── жизненный цикл ──────────────────────────────────────────────────────

    async def start(self):
        self._cond = asyncio.Condition()
        app = web.Application()
        app.router.add_get("/api", self._ws_handler)
        app.router.add_get("/{path:.*}", self._static_handler)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        for p in self.extra_ports:
            await web.TCPSite(self._runner, self.host, p).start()
        return self

    async def stop(self):
        for t in list(self._tasks):
            t.cancel()
        for c in list(self.connections):
            await c.ws.close()
        if self._runner:
            await self._runner.cleanup()

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    @property
    def ws_url(self):
        return f"ws://{self.host}:{self.port}/api"

    def url(self, path="", **query):
        """Адрес страницы; ?gw= говорит ей, где шлюз."""
        q = {"gw": self.ws_url, **query}
        return f"http://{self.host}:{self.port}/{path.lstrip('/')}?{urllib.parse.urlencode(q)}"

    # ── маршруты ────────────────────────────────────────────────────────────

    def route(self, match, handler):
        """match — имя FID, префикс "uart2.*" или функция fid → bool;
        handler — async fn(gw, req). Поздний маршрут главнее раннего."""
        if isinstance(match, str):
            m = match
            match = (lambda f: f.startswith(m[:-1])) if m.endswith("*") else (lambda f: f == m)
        self.routes.insert(0, (match, handler))

    def _route_for(self, fid):
        for match, handler in self.routes:
            if match(fid):
                return handler
        return None

    # ── пульт теста ─────────────────────────────────────────────────────────

    async def expect(self, fid=None, *, timeout=3.0, match=None):
        """Следующий необслуженный запрос с этим FID (и проходящий match)."""
        found = []

        def take():
            for i, r in enumerate(self._pending):
                if (fid is None or r.fid == fid) and (match is None or match(r)):
                    found.append(self._pending.pop(i))
                    return True
            return False

        async with self._cond:
            try:
                await asyncio.wait_for(self._cond.wait_for(take), timeout)
            except asyncio.TimeoutError:
                seen = ", ".join(repr(r) for r in self._pending) or "ничего"
                raise AssertionError(f"не дождались {fid or 'запроса'} за {timeout} с; в очереди: {seen}")
            return found[0]

    async def expect_none(self, fid=None, *, within=0.5, match=None):
        """За within секунд страница не прислала такого запроса."""
        try:
            r = await self.expect(fid, timeout=within, match=match)
        except AssertionError:
            return
        raise AssertionError(f"не ждали, а пришло: {r!r}")

    async def expect_connect(self, *, timeout=3.0, after=0):
        """Соединение, открытое после того, как их было `after`."""
        async with self._cond:
            try:
                await asyncio.wait_for(self._cond.wait_for(
                    lambda: bool(self.connections) and self.connections[-1].id > after), timeout)
            except asyncio.TimeoutError:
                raise AssertionError(f"страница не подключилась за {timeout} с")
            return self.connections[-1]

    async def push(self, fid, arg=None, *, sta=None, sid=None, conn=None):
        """Кадр странице без запроса. По умолчанию — как рассылка прибора
        (кадр приёма, смена настроек): БЕЗ SID. sid= — кадр конкретному вызову."""
        for c in ([conn] if conn else list(self.connections)):
            await c.send(fid, sid, arg=arg, sta=sta)

    def spawn(self, coro):
        """Фоновая задача шлюза: отменяется в stop(), исключение — в gw.errors."""
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._task_done)
        return t

    async def push_raw(self, text, conn=None):
        """Текст странице как есть, без кодирования: битый JSON, чужие поля."""
        for c in ([conn] if conn else list(self.connections)):
            if not c.alive or c.ws.closed:
                continue
            try:
                await c.ws.send_str(text)
            except (ConnectionResetError, RuntimeError):
                c.alive = False

    async def drop(self, conn=None):
        """Обрыв без закрытия WebSocket: браузер увидит код 1006. Соединение
        сразу выбывает из connections."""
        for c in ([conn] if conn else list(self.connections)):
            c.alive = False
            if c in self.connections:
                self.connections.remove(c)
            c.transport.close()

    async def close(self, code=1000, conn=None):
        """Закрытие WebSocket прибором с кодом."""
        for c in ([conn] if conn else list(self.connections)):
            await c.ws.close(code=code)

    def clear(self):
        self._pending.clear()

    # ── сервер ──────────────────────────────────────────────────────────────

    async def _notify(self):
        async with self._cond:
            self._cond.notify_all()

    async def _ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        conn = Conn(ws, request.transport)
        self.connections.append(conn)
        try:
            await self._notify()
            if self.on_connect:
                await self.on_connect(conn)
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._on_frame(conn, msg.data)
        except Exception as e:      # noqa: BLE001 — копим, тест увидит
            self.errors.append(e)
        finally:
            conn.alive = False
            if conn in self.connections:
                self.connections.remove(conn)
            conn.closed.set_result(True)
            await self._notify()
        return ws

    async def _on_frame(self, conn, text):
        try:
            fid, sid, has_arg, arg = protocol.decode(text)
        except protocol.ProtocolError as e:
            await conn.send(e.fid, None, sta=e.sta)
            return
        conn.sids[fid] = sid
        req = Request(conn, fid, sid, has_arg, arg, text)
        self.history.append(req)
        handler = self._route_for(fid)
        if handler:
            # маршрут не задерживает приём: ответ может прийти с задержкой
            self.spawn(handler(self, req))
            return
        self._pending.append(req)
        await self._notify()

    def _task_done(self, t):
        self._tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            self.errors.append(t.exception())

    async def _static_handler(self, request):
        rel = request.match_info["path"]
        if rel in self.files:
            ctype = mimetypes.guess_type(rel)[0] or "text/plain"
            return web.Response(text=self.files[rel], content_type=ctype.split(";")[0],
                                headers={"Cache-Control": "no-store"})
        p = (self.root / rel).resolve()
        if not p.is_relative_to(self.root):
            raise web.HTTPNotFound()
        if p.is_dir():
            p = p / "index.html"
        if not p.is_file():
            raise web.HTTPNotFound()
        ctype = mimetypes.guess_type(p.name)[0] or "text/plain"
        return web.FileResponse(p, headers={"Content-Type": ctype, "Cache-Control": "no-store"})
