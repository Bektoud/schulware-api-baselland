"""F5 BIG-IP APM portal support (e.g. portal.sbl.ch/my.policy)."""

import httpx
import pytest

from src.api.url_guard import validate_base_url
from src.application.commands import refresh_token_command as cmd
from src.application.services import f5_apm_login_service as f5
from src.application.services import native_login_service as native


def test_validate_base_url_strips_my_policy():
    assert validate_base_url("https://portal.sbl.ch/my.policy") == "https://portal.sbl.ch"
    assert validate_base_url("https://portal.sbl.ch/my.policy/") == "https://portal.sbl.ch"


@pytest.mark.asyncio
async def test_detect_login_mode_recognizes_f5_apm():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/authorize.php":
            return httpx.Response(302, headers={"Location": "/my.policy"})
        if request.url.path == "/my.policy":
            return httpx.Response(200, text='<script>appLoader.configure({"pageType":"logon"});</script>')
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    mode = await native.detect_login_mode("https://portal.sbl.ch", transport=transport)
    assert mode == "f5_apm"


@pytest.mark.asyncio
async def test_f5_apm_login_extracts_cookies_and_web_session():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/" and request.method == "GET":
            return httpx.Response(
                302,
                headers={"Location": "/my.policy", "Set-Cookie": "MRHSession=mrh123; path=/"},
            )
        if request.url.path == "/my.policy" and request.method == "GET":
            return httpx.Response(200, text='<script>appLoader.configure({"pageType":"logon"});</script>')
        if request.url.path == "/my.policy" and request.method == "POST":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "PHPSESSID=php456; path=/"},
                text='<a href="index.php?pageid=21311&id=deadbeef99&transid=abc12345">Noten</a>',
            )
        if request.url.path == "/authorize.php":
            return httpx.Response(302, headers={"Location": "https://schulnetz.web.app/callback?code=authcode1"})
        if request.url.path == "/token.php" and request.method == "POST":
            return httpx.Response(200, json={"access_token": "tok_abc", "refresh_token": "ref_xyz"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    cookies, info, access, refresh, schulnetz_base = await f5.f5_apm_login(
        "https://portal.sbl.ch", "student", "secret", transport=transport
    )
    assert cookies["MRHSession"] == "mrh123"
    assert cookies["PHPSESSID"] == "php456"
    assert info["id"] == "deadbeef99"
    assert info["transid"] == "abc12345"
    assert access == "tok_abc"
    assert refresh == "ref_xyz"
    assert schulnetz_base == "https://portal.sbl.ch"


@pytest.mark.asyncio
async def test_f5_apm_login_handles_webtop_redirect_to_schulnetz():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/" and request.method == "GET":
            return httpx.Response(
                302,
                headers={"Location": "/my.policy", "Set-Cookie": "MRHSession=mrh999; path=/"},
            )
        if request.url.path == "/my.policy" and request.method == "GET":
            return httpx.Response(200, text='<script>appLoader.configure({"pageType":"logon"});</script>')
        if request.url.path == "/my.policy" and request.method == "POST":
            return httpx.Response(
                200,
                text='<script>appLoader.configure({"pageType":"webtop"});</script>',
            )
        if request.url.path == "/index.php":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "PHPSESSID=php777; path=/"},
                text='<a href="index.php?pageid=21311&id=cafe1234&transid=beef5678">Noten</a>',
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    cookies, info, access, refresh, schulnetz_base = await f5.f5_apm_login(
        "https://portal.sbl.ch", "student", "secret", transport=transport
    )
    assert cookies["MRHSession"] == "mrh999"
    assert cookies["PHPSESSID"] == "php777"
    assert info["id"] == "cafe1234"
    assert info["transid"] == "beef5678"
    assert access is None
    assert schulnetz_base == "https://portal.sbl.ch"


@pytest.mark.asyncio
async def test_login_handler_routes_f5_apm(monkeypatch):
    async def detect(base, user_agent=None):
        return "f5_apm"

    async def fake_f5(base, username, password, user_agent=None, totp_code=None):
        return {"MRHSession": "mrh1", "PHPSESSID": "php1"}, {"id": "u1", "transid": "t1"}, None, None, "https://portal.sbl.ch/seksi"

    monkeypatch.setattr(cmd, "detect_login_mode", detect)
    monkeypatch.setattr(cmd, "f5_apm_login", fake_f5)

    res = await cmd.LoginHandler().handle(
        cmd.LoginCommand(schulnetz_base_url="https://portal.sbl.ch", email="student", password="pw")
    )
    assert res.success is True
    assert res.session_id == "php1"
    assert res.web_session_user_id == "u1"
    assert res.web_session_trans_id == "t1"
    assert {"name": "MRHSession", "value": "mrh1"} in res.session_cookies
