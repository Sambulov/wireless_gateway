import base64

LINES = "els => els.map(e => [e.className, e.textContent])"


def chunk(text, pos=0):
    data = text if isinstance(text, bytes) else text.encode()
    return {"POS": pos, "LOG": base64.b64encode(data).decode()}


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
    await gw.push("sys.log", chunk(data[1:cut], 1))
    await gw.push("sys.log", chunk(data[cut:], cut))
    await page.wait_for_function("document.getElementById('log').textContent.endsWith('end')")
    assert await lines(page, 2) == [["E", "E (1) app: ёж"], ["", "end"]]


async def test_lost_bytes_and_clear(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk("a\n", 100))
    await gw.push("sys.log", chunk("b\n", 114))
    assert await lines(page, 3) == [["", "a"], ["note", "— пропущено 12 байт —"], ["", "b"]]
    await page.click("#clear")
    await gw.push("sys.log", chunk("b\n", 116))
    assert await lines(page, 1) == [["", "b"]]


async def test_follow_can_be_switched_off(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk("line\n" * 300))
    await lines(page, 300)
    at_bottom = "(e => e.scrollHeight - e.scrollTop - e.clientHeight < 2)(document.getElementById('log'))"
    assert await page.evaluate(at_bottom)
    await page.uncheck("#follow")
    await gw.push("sys.log", chunk("more\n" * 50, 1500))
    await lines(page, 350)
    assert not await page.evaluate(at_bottom)


async def test_reconnects_and_subscribes_again(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk("a\n"))
    await lines(page, 1)
    await gw.drop()
    again = await gw.expect("sys.log", timeout=5)
    await again.status(1)
    await again.respond(chunk("b\n"))
    assert [t for _, t in await lines(page, 3)] == [
        "a", "— связь восстановлена, дальше последние сообщения прибора —", "b"]


async def test_new_lines_wait_for_history(page, gw):
    await page.goto(gw.url("log.html"))
    req = await gw.expect("sys.log")
    await gw.push("sys.log", chunk("early\n", 4))
    await req.status(1)
    await gw.push("sys.log", chunk("next\n", 10))
    await req.respond(chunk("one\nearly\n"))
    await gw.push("sys.log", chunk("xt\nnew\n", 12))
    assert [t for _, t in await lines(page, 4)] == ["one", "early", "next", "new"]


async def test_history_left_out_is_noted(page, gw):
    req = await opened(page, gw)
    await req.respond(chunk(""))
    await gw.push("sys.log", chunk("new\n", 500))
    assert [t for _, t in await lines(page, 2)] == ["— пропущено 500 байт —", "new"]


async def test_subscribes_again_when_device_has_no_memory(page, gw):
    await page.goto(gw.url("log.html"))
    await (await gw.expect("sys.log")).status(0x80000006)
    again = await gw.expect("sys.log", timeout=5)
    await again.status(1)
    await again.respond(chunk("a\n"))
    await page.wait_for_function("document.getElementById('log').textContent.endsWith('a')")


async def test_old_firmware(page, gw):
    await page.goto(gw.url("log.html"))
    await (await gw.expect("sys.log")).status(0x8000000E)
    await page.wait_for_function("document.getElementById('state').textContent === 'Прошивка без журнала'")


async def test_history_in_parts_then_new_lines(page, gw):
    req = await opened(page, gw)
    await req.respond({**chunk("one\ntw", 100), "MORE": 1})
    await gw.push("sys.log", chunk("three\n", 108))
    await req.respond(chunk("o\n", 106))
    await gw.push("sys.log", chunk("four\n", 114))
    assert [t for _, t in await lines(page, 4)] == ["one", "two", "three", "four"]


async def restart_shown(page, gw, info):
    await page.goto(gw.url("log.html"))
    await (await gw.expect("sys.info")).respond(info)
    await page.wait_for_function("document.getElementById('restart').textContent !== ''")
    return await page.text_content("#restart"), await page.get_attribute("#restart", "class")


async def test_restart_after_failure_in_header(page, gw):
    assert await restart_shown(page, gw, {"RESTART": "переполнен стек задачи <b>x</b>", "RESTART_FAILED": True}) == (
        "Перезапуск после сбоя: переполнен стек задачи <b>x</b>", "failed")


async def test_normal_start_in_header(page, gw):
    assert await restart_shown(page, gw, {"RESTART": "включение питания", "RESTART_FAILED": False}) == (
        "Запуск: включение питания", "")
