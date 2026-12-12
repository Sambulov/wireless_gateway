"""sys.files на ПК — настоящий список каталога страниц, по форме прошивки."""
import json

import aiohttp
import pytest

from gw import TestGateway
from gw.files import listing, sanitize, sys_files


def test_sanitize_like_firmware():
    assert sanitize("//terminal///x/") == "/terminal/x"
    assert sanitize("/") == "/"
    for bad in ("terminal", "/a/../b", "/./a", "", None, 5):
        assert sanitize(bad) is None


def make_tree(tmp_path):
    (tmp_path / "terminal").mkdir()
    (tmp_path / "terminal" / "index.html").write_text("<title>T</title>")
    (tmp_path / "a.html").write_text("abc")
    (tmp_path / ".swp").write_text("x")
    return tmp_path


def test_listing_root_and_subdir(tmp_path):
    root = make_tree(tmp_path)
    out = listing(root, None)
    assert (out["STA"], out["PATH"], "PARENT" in out) == ("0x00000000", "/", False)
    assert out["FILES"] == [{"NAME": "a.html", "SIZE": 3, "DIR": False},
                            {"NAME": "terminal", "SIZE": 0, "DIR": True}]
    sub = listing(root, "/terminal")
    assert (sub["PARENT"], [f["NAME"] for f in sub["FILES"]]) == ("/", ["index.html"])


def test_listing_refuses_escape_and_missing(tmp_path):
    root = make_tree(tmp_path)
    assert listing(root, "/../etc") == {"STA": "0x80000003", "TOTAL": 2_162_688, "USED": 0, "ERR": "PATH"}
    missing = listing(root, "/nope")
    assert (missing["STA"], missing["ERR"], missing["FILES"]) == ("0x80000003", "FS", [])


async def test_route_answers_over_websocket(tmp_path):
    async with TestGateway(make_tree(tmp_path)) as gw:
        gw.route("sys.files", sys_files)
        async with aiohttp.ClientSession() as s, s.ws_connect(gw.ws_url) as ws:
            await ws.send_str('{"FID":"sys.files","SID":3,"ARG":{"PATH":"/terminal"}}')
            reply = json.loads((await ws.receive(timeout=2)).data)
        assert reply["SID"] == "0x00000003"
        assert [f["NAME"] for f in reply["ARG"]["FILES"]] == ["index.html"]
        assert not gw.errors
