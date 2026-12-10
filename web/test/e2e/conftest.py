"""Фикстуры e2e: шлюз-посредник (gw) и страница в настоящем Chrome (page).

Браузер — системный Chrome через Playwright (channel="chrome"), скачивать
браузеры Playwright не нужно. Другой — переменной CHROME=/путь/к/chrome.
Нет ни Playwright, ни Chrome — тесты пропускаются.
"""
import os
import pathlib
import shutil

import pytest

from gw import TestGateway

ROOT = pathlib.Path(__file__).resolve().parents[3]
FLASH = ROOT / "main" / "flash_data"

pw = pytest.importorskip("playwright.async_api")
CHROME = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
if not CHROME:
    pytest.skip("нет Chrome", allow_module_level=True)


@pytest.fixture
async def gw():
    async with TestGateway(FLASH) as g:
        yield g
        assert not g.errors, f"исключения в шлюзе: {g.errors!r}"


@pytest.fixture
async def browser():
    async with pw.async_playwright() as p:
        b = await p.chromium.launch(executable_path=CHROME, headless=True)
        yield b
        await b.close()


@pytest.fixture
async def page(browser):
    """Чистый профиль на тест; ошибка JS на странице роняет тест."""
    ctx = await browser.new_context()
    pg = await ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    yield pg
    await ctx.close()
    assert not errors, f"ошибки JS на странице: {errors}"
