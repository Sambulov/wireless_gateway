"""Главная (main/flash_data/index.html): список страниц прибора из sys.files.

На ПК sys.files отвечает настоящим списком main/flash_data (gw/files.py),
поэтому главная показывает настоящие страницы; под фаззингом sys.files —
случайный ответ, и главная должна его пережить."""
import asyncio
import html
import os
import pathlib
import re
import urllib.parse

import pytest

from gw.files import sys_files
from gw.fuzz import FuzzGateway

FLASH = pathlib.Path(__file__).resolve().parents[3] / "main" / "flash_data"
SEEDS = list(range(int(os.environ.get("FUZZ_SEEDS", "4"))))
GARBAGE = ("undefined", "NaN", "[object", "null")
STATE_DONE = "!document.getElementById('state').textContent.includes('ищем')"


async def links(page):
    return await page.eval_on_selector_all(
        "a.page", "as => as.map(a => [a.querySelector('b').textContent, a.getAttribute('href')])")


def expected_pages():
    """Страницы main/flash_data по тому же правилу, что у главной: *.html в
    корне кроме index.html и каталоги с index.html; название — <title>."""
    found = {}
    for p in sorted(FLASH.iterdir()):
        if p.is_file() and p.suffix == ".html" and p.name != "index.html":
            found[title_of(p)] = "/" + urllib.parse.quote(p.name)
        elif p.is_dir() and (p / "index.html").is_file():
            found[title_of(p / "index.html")] = "/" + urllib.parse.quote(p.name) + "/"
    return found


def title_of(path):
    m = re.search(r"<title[^>]*>([^<]*)</title>", path.read_text(encoding="utf-8"), re.I)
    return " ".join(html.unescape(m.group(1)).split()) if m else path.name


async def test_home_lists_real_pages(page, gw):
    gw.route("sys.files", sys_files)
    await page.goto(gw.url())
    await page.wait_for_function(STATE_DONE)
    query = gw.url().split("?", 1)[1]
    got = {title: href.split("?")[0] for title, href in await links(page)}
    assert got == expected_pages()
    assert "Терминал UART" in got and "SUTO S111" in got        # правило не пусто
    assert all(href.endswith("?" + query) for _, href in await links(page))
    assert await page.text_content("#state") == f"страниц: {len(got)}"
    for conn in list(gw.connections):                           # сокет главная закрывает сама
        await asyncio.wait_for(conn.closed, 2)


async def titles_in(page, box):
    return await page.eval_on_selector_all(f"{box} a.page b", "bs => bs.map(b => b.textContent)")


async def test_system_pages_stand_apart_on_the_right(page, gw):
    async def config_page(route):
        await route.fulfill(status=200, body="ok")
    gw.route("sys.files", sys_files)
    await page.route("**/config", config_page)
    await page.goto(gw.url())
    await page.wait_for_function(STATE_DONE)
    assert await titles_in(page, "#system") == ["Журнал прибора", "Настройки шлюза"]
    assert await page.text_content("#system h2") == "Система"
    assert set(await titles_in(page, "#pages")) == set(expected_pages()) - {"Журнал прибора"}
    pages, system = [await page.locator(s).bounding_box() for s in ("#pages", "#system")]
    assert system["x"] >= pages["x"] + pages["width"]


async def test_no_system_section_without_its_pages(page, gw):
    async def files(g, req):
        await req.respond({"STA": "0x00000000", "FILES": [{"NAME": "modbus.html", "DIR": False}]})
    async def missing(route):
        await route.fulfill(status=404)
    gw.route("sys.files", files)
    await page.route("**/config", missing)
    await page.goto(gw.url())
    await page.wait_for_function(STATE_DONE)
    assert len(await titles_in(page, "#pages")) == 1
    assert not await page.is_visible("#system")


async def test_home_link_opens_page(page, gw):
    gw.route("sys.files", sys_files)
    await page.goto(gw.url())
    await page.click("text=Терминал UART")
    await page.wait_for_selector(".xterm-rows")


async def test_home_without_gateway_reports_error(page, gw):
    await page.clock.install()
    await page.goto(gw.url())            # sys.files никто не отвечает
    await gw.expect("sys.files")
    await page.clock.fast_forward(6000)
    await page.wait_for_function("document.getElementById('state').className === 'err'")
    assert "шлюз не ответил" in await page.text_content("#state")


async def test_home_gateway_closes_socket_reports_cause(page, gw):
    async def close(g, req):
        await g.close(code=1013)
    gw.route("sys.files", close)
    await page.goto(gw.url())
    await page.wait_for_function("document.getElementById('state').className === 'err'", timeout=3000)
    assert "закрыта (код 1013)" in await page.text_content("#state")


@pytest.mark.parametrize("seed", SEEDS)
async def test_home_survives_fuzzed_listing(page, gw, seed):
    FuzzGateway(gw, seed=seed, noise=0.3, delay_max=0.05).install()
    await page.goto(gw.url())
    await page.wait_for_function(STATE_DONE, timeout=20000)
    text = await page.inner_text("header") + await page.inner_text("main")
    assert not any(g in text for g in GARBAGE), text
