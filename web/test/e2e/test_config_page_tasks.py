import pathlib

import pytest

PAGE = pathlib.Path(__file__).resolve().parents[3] / "main" / "config_page.html"
ROWS = "rows => rows.map(r => [...r.cells].map(c => c.textContent))"


def task(name, prio, load, stack):
    return {"NAME": name, "PRIO": prio, "LOAD": load, "STACK": stack}


@pytest.fixture
async def config_page_on_test_gateway(page, gw):
    gw.files["config.html"] = PAGE.read_text(encoding="utf-8")
    await page.add_init_script(
        "window.WebSocket = class extends WebSocket {"
        f" constructor() {{ super({gw.ws_url!r}); }} }};")
    return page


async def rows(page):
    return await page.eval_on_selector_all("#cpu-tasks tr", ROWS)


async def test_table_sorted_by_load(config_page_on_test_gateway, gw):
    config = config_page_on_test_gateway
    await config.goto(gw.url("config.html"))
    req = await gw.expect("sys.tasks")
    await req.respond({"STA": "0x00000000", "AGE_MS": 3400, "TASKS": [
        task("api_work", 5, 32, 4100), task("IDLE0", 0, 910, 700),
        task("IDLE1", 0, 1000, 712), task("<b>x</b>", 6, 0, 0)]})
    await config.wait_for_selector("#cpu-tasks tr")
    assert await rows(config) == [
        ["IDLE1", "0", "100,0 %", "712 Б"], ["IDLE0", "0", "91,0 %", "700 Б"],
        ["api_work", "5", "3,2 %", "4100 Б"], ["<b>x</b>", "6", "0,0 %", "0 Б"]]
    assert await config.text_content("#cpu-cores") == "ядро 0: 9,0 %, ядро 1: 0,0 %"
    assert await config.text_content("#cpu-age") == "Проценты — от одного ядра, замеру 3 с"


async def test_no_sample_yet(config_page_on_test_gateway, gw):
    config = config_page_on_test_gateway
    await config.goto(gw.url("config.html"))
    req = await gw.expect("sys.tasks")
    await req.respond({"STA": "0x00000000", "AGE_MS": 0, "TASKS": []})
    await config.wait_for_function("document.getElementById('cpu-age').textContent")
    assert await rows(config) == []
    assert await config.text_content("#cpu-cores") == "—"
    assert await config.text_content("#cpu-age") == "Замера ещё не было"


async def test_polled_and_replaced(config_page_on_test_gateway, gw):
    config = config_page_on_test_gateway
    await config.goto(gw.url("config.html"))
    for load, text in ((10, "1,0 %"), (20, "2,0 %")):
        req = await gw.expect("sys.tasks", timeout=7)
        await req.respond({"STA": "0x00000000", "AGE_MS": 0, "TASKS": [task("a", 1, load, 5)]})
        await config.wait_for_function(
            "t => document.querySelector('#cpu-tasks td:nth-child(3)')?.textContent === t", arg=text)
        assert len(await rows(config)) == 1


async def test_old_firmware_without_method(config_page_on_test_gateway, gw):
    config = config_page_on_test_gateway
    await config.goto(gw.url("config.html"))
    req = await gw.expect("sys.tasks")
    await req.status(0x8000000E)
    await config.wait_for_timeout(200)
    assert await rows(config) == []
