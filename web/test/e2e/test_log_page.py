import base64

LINES = "els => els.map(e => [e.className, e.textContent])"


def chunk(text, lost=0):
    data = text if isinstance(text, bytes) else text.encode()
    return {"LOST": lost, "LOG": base64.b64encode(data).decode()}


async def opened(page, gw):
    await page.goto(gw.url("log.html"))
    req = await gw.expect("sys.log")
    assert req.has_arg
    await req.status(1)
    return req


async def lines(page, count):
    await page.wait_for_function("n => document.querySelectorAll('#log div').length === n", arg=count)
    return await page.eval_on_selector_all("#log div", LINES)


async def test_lines_coloured_by_level_and_shown_as_text(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk("E (1) app: беда\r\nW (2) x: <b>y</b>\nI (3) z: 1\nпросто\n"))
    assert await lines(page, 4) == [
        ["E", "E (1) app: беда"], ["W", "W (2) x: <b>y</b>"], ["I", "I (3) z: 1"], ["", "просто"]]
    assert await page.text_content("#state") == "Подключено"


async def test_line_and_letter_split_between_chunks(page, gw):
    req = await opened(page, gw)
    data = "E (1) app: ёж\nend".encode()
    cut = data.index("ё".encode()) + 1
    await req.respond(chunk(data[:1]))
    await req.respond(chunk(data[1:cut]))
    await req.respond(chunk(data[cut:]))
    await page.wait_for_function("document.getElementById('log').textContent.endsWith('end')")
    assert await lines(page, 2) == [["E", "E (1) app: ёж"], ["", "end"]]


async def test_lost_bytes_and_clear(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk("a\n", lost=12))
    assert await lines(page, 2) == [["note", "— пропущено 12 байт —"], ["", "a"]]
    await page.click("#clear")
    await req.respond(chunk("b\n"))
    assert await lines(page, 1) == [["", "b"]]


async def test_follow_can_be_switched_off(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk("line\n" * 300))
    await lines(page, 300)
    at_bottom = "(e => e.scrollHeight - e.scrollTop - e.clientHeight < 2)(document.getElementById('log'))"
    assert await page.evaluate(at_bottom)
    await page.uncheck("#follow")
    await req.respond(chunk("more\n" * 50))
    await lines(page, 350)
    assert not await page.evaluate(at_bottom)


async def test_reconnects_and_subscribes_again(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk("a\n"))
    await lines(page, 1)
    await gw.drop()
    again = await gw.expect("sys.log", timeout=5)
    await again.respond(chunk("b\n"))
    assert [t for _, t in await lines(page, 3)] == [
        "a", "— связь восстановлена, дальше последние сообщения прибора —", "b"]


async def test_old_firmware(page, gw):
    await page.goto(gw.url("log.html"))
    await (await gw.expect("sys.log")).status(0x8000000E)
    await page.wait_for_function("document.getElementById('state').textContent === 'Прошивка без журнала'")
