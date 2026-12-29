"""Адрес шлюза у страниц приборов — из gateway_url.js, как у терминала:
?gw= с того же хоста или loopback, без него — порт 81 прибора."""
import pytest

PAGES = ["modbus.html", "innovert.html", "innovert_isd.html", "suto_s111.html", "log.html"]


async def ws_url_of(page, url):
    """Куда страница открывает WebSocket при загрузке (соединение перехватывается)."""
    seen = []
    await page.route_web_socket("**", lambda ws: seen.append(ws.url))
    await page.goto(url)
    for _ in range(100):
        if seen:
            break
        await page.wait_for_timeout(20)
    return seen[0] if seen else None


@pytest.mark.parametrize("name", PAGES)
async def test_page_connects_to_gw_param(page, gw, name):
    await page.goto(gw.url(name))
    await gw.expect_connect()


@pytest.mark.parametrize("name", PAGES)
async def test_page_without_gw_param_goes_to_port_81(page, gw, name):
    plain = f"http://{gw.host}:{gw.port}/{name}"
    assert await ws_url_of(page, plain) == f"ws://{gw.host}:81/api"


@pytest.mark.parametrize("name", PAGES)
async def test_page_ignores_foreign_gw_param(page, gw, name):
    evil = f"http://{gw.host}:{gw.port}/{name}?gw=ws://evil.example:1/api"
    assert await ws_url_of(page, evil) == f"ws://{gw.host}:81/api"
