"""F5 BIG-IP APM login support (e.g. Baselland portal.sbl.ch/my.policy).

Some cantonal portals place F5 BIG-IP APM in front of Schulnetz on the same
domain. Visiting the root or ``/authorize.php`` sets ``MRHSession`` and
redirects to ``/my.policy``. Submitting ``username`` and ``password`` to
``/my.policy`` unlocks the F5 APM session so Schulnetz web pages and OAuth
endpoints can be reached within the same cookie jar.
"""

import html
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from src.api.auth.auth import SCHULNETZ_CLIENT_ID, generate_oauth_url
from src.application.services.web_session_service import WEB_HEADERS, _extract_session_info
from src.infrastructure.logging_config import get_logger

logger = get_logger("f5_apm_login")

MAX_HOPS = 10
_APPLOADER_RE = re.compile(r"appLoader\.configure\((\{.*?\})\);", re.S)


class F5ApmLoginFailed(Exception):
    pass


def _parse_apmui_config(html: str) -> dict | None:
    """Extract the JSON object passed to ``appLoader.configure(...)``."""
    match = _APPLOADER_RE.search(html or "")
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except ValueError:
        return None


def is_f5_apm_page(url: str, html: str) -> bool:
    """True when the response is an F5 BIG-IP APM logon/session page."""
    lower_url = (url or "").lower()
    if "/my.policy" in lower_url:
        return True
    return "apmui.AppLoader" in (html or "") or "/public/include/js/modern/" in (html or "")


def _is_logon_page(html: str) -> bool:
    cfg = _parse_apmui_config(html)
    if cfg is not None:
        return cfg.get("pageType") == "logon"
    return "apmui.AppLoader" in (html or "") or "/public/include/js/modern/" in (html or "")


def _extract_apmui_error(html: str) -> str | None:
    cfg = _parse_apmui_config(html)
    if not cfg:
        return None
    for key in ("error", "errorMessage", "message"):
        val = cfg.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    logon = cfg.get("logon") or {}
    if isinstance(logon, dict):
        for key in ("error", "errorMessage", "message"):
            val = logon.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _extract_code_from_url(url: str) -> str | None:
    query = urlparse(url).query
    codes = parse_qs(query).get("code")
    return codes[0] if codes else None


def _extract_auto_submit_form(url: str, html_text: str) -> tuple[str, dict[str, str]] | None:
    """Extract an auto-submitted SAML/SSO HTML form (action + hidden inputs)."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    form = soup.find("form")
    if not form:
        return None
    action = form.get("action")
    if not action:
        return None
    fields: dict[str, str] = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if name:
            fields[name] = inp.get("value") or ""
    if not any(k in fields for k in ("SAMLResponse", "SAMLRequest", "RelayState", "wresult")):
        return None
    return urljoin(url, html.unescape(action)), fields


async def _follow_sso(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """GET a URL and follow up to 4 SAML/SSO auto-submit HTML forms."""
    resp = await client.get(url)
    for _ in range(4):
        form = _extract_auto_submit_form(str(resp.url), resp.text)
        if not form:
            break
        action_url, fields = form
        resp = await client.post(action_url, data=fields)
    return resp


async def _try_mobile_oauth(
    client: httpx.AsyncClient, base_url: str
) -> tuple[str | None, str | None]:
    """Attempt the Schulnetz mobile PKCE flow inside an F5-authenticated client."""
    auth = generate_oauth_url(base_url, auth_type="mobile")
    resp = await client.get(auth["auth_url"], follow_redirects=False)
    for _ in range(MAX_HOPS):
        if not resp.is_redirect:
            break
        location = resp.headers.get("location", "")
        code = _extract_code_from_url(location)
        if code:
            token_resp = await client.post(
                f"{base_url}/token.php",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": "https://schulnetz.web.app/callback",
                    "client_id": SCHULNETZ_CLIENT_ID,
                    "code_verifier": auth["code_verifier"],
                },
            )
            if token_resp.status_code == 200:
                try:
                    data = token_resp.json()
                    return data.get("access_token"), data.get("refresh_token")
                except ValueError:
                    return None, None
            return None, None
        resp = await client.get(urljoin(str(resp.url), location), follow_redirects=False)
    return None, None


async def f5_apm_login(
    base_url: str,
    username: str,
    password: str,
    user_agent: str | None = None,
    totp_code: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[str, str], dict, str | None, str | None, str]:
    """Authenticate against an F5 BIG-IP APM portal and extract Schulnetz session + optional tokens."""
    base = base_url.rstrip("/")
    parsed_in = urlparse(base)
    origin = f"{parsed_in.scheme}://{parsed_in.netloc}"
    headers = {**WEB_HEADERS, **({"User-Agent": user_agent} if user_agent else {})}
    async with httpx.AsyncClient(
        headers=headers, follow_redirects=True, timeout=30.0, transport=transport
    ) as client:
        landing = await client.get(f"{base}/")
        if is_f5_apm_page(str(landing.url), landing.text):
            post_url = str(landing.url) if "/my.policy" in str(landing.url).lower() else f"{origin}/my.policy"
            landing = await client.post(
                post_url,
                data={"username": username, "password": password, "vhost": "standard"},
                headers={"Referer": post_url, "Origin": origin},
            )

            # Handle optional 2nd-step MFA/challenge page on F5 APM.
            if _is_logon_page(landing.text):
                cfg = _parse_apmui_config(landing.text) or {}
                fields = ((cfg.get("logon") or {}).get("form") or {}).get("fields") or []
                field_names = [f.get("name") for f in fields if isinstance(f, dict) and f.get("name")]
                has_password = "password" in field_names
                if not has_password and field_names and totp_code:
                    challenge_url = str(landing.url) if "/my.policy" in str(landing.url).lower() else f"{origin}/my.policy"
                    landing = await client.post(
                        challenge_url,
                        data={field_names[0]: totp_code, "vhost": "standard"},
                        headers={"Referer": challenge_url, "Origin": origin},
                    )

            if _is_logon_page(landing.text):
                err = _extract_apmui_error(landing.text)
                cfg = _parse_apmui_config(landing.text) or {}
                fields = ((cfg.get("logon") or {}).get("form") or {}).get("fields") or []
                field_names = [f.get("name") for f in fields if isinstance(f, dict) and f.get("name")]
                if field_names and "password" not in field_names:
                    raise F5ApmLoginFailed(f"Portal requires 2FA/challenge ({', '.join(field_names)})")
                raise F5ApmLoginFailed(
                    f"Portal login rejected: {err}" if err else "Portal login rejected (wrong credentials or MFA required)"
                )

        info = _extract_session_info(str(landing.url), landing.text) or {}
        schulnetz_base = base
        post_cfg = _parse_apmui_config(landing.text)
        logger.info(
            "F5 APM post-login url=%s pageType=%s has_id=%s",
            landing.url,
            post_cfg.get("pageType") if post_cfg else None,
            bool(info.get("id")),
        )

        if not info.get("id") or not info.get("transid"):
            candidate_urls: list[str] = []
            # Check F5 APM webtop resource list and any links in the landing HTML/JSON
            for m in re.findall(r'https?://[^\s"\'<>]+|/[a-zA-Z0-9_./-]+(?:index\.php|loginto\.php|schulnetz|sal)[^\s"\'<>]*', landing.text, re.I):
                candidate_urls.append(urljoin(base + "/", m))
            try:
                res_list = await client.get(f"{origin}/vdesk/resource_list.xml?resourcetype=res")
                if res_list.status_code == 200:
                    xml_text = res_list.text
                    params_to_query: list[tuple[str, str]] = []
                    try:
                        root = ET.fromstring(xml_text)
                        for entry in root.findall(".//entry"):
                            param_name = entry.attrib.get("param")
                            if param_name in ("saml_res", "wl_list") and entry.text:
                                params_to_query.append((param_name, entry.text.strip()))
                                if param_name == "saml_res":
                                    for res_name in entry.text.strip().split():
                                        candidate_urls.append(f"{base}/saml/idp/res?id={res_name}")
                    except ET.ParseError:
                        pass

                    if params_to_query:
                        # F5 ResourceLoader joins multiple resources per param with '+' and keeps '/' unencoded.
                        query_str = "&".join(
                            f"{k}={'+'.join(v.split())}" for k, v in params_to_query
                        )
                        info_url = f"{origin}/vdesk/resource_info_v2.xml?{query_str}"
                        info_resp = await client.get(info_url)
                        logger.info(
                            "F5 APM resource_info_v2 status=%s len=%d body=%s",
                            info_resp.status_code,
                            len(info_resp.text),
                            info_resp.text[:1000].replace("\n", " "),
                        )
                        if info_resp.status_code == 200:
                            try:
                                info_root = ET.fromstring(info_resp.text)
                                for elem in info_root.iter():
                                    for val in [elem.text, *elem.attrib.values()]:
                                        if not val:
                                            continue
                                        v = html.unescape(val.strip())
                                        if v.startswith(("http://", "https://", "/")) and not v.lower().endswith(
                                            (".png", ".jpg", ".jpeg", ".svg", ".gif", ".css", ".js", ".ico")
                                        ) and not v.startswith("/public/"):
                                            candidate_urls.append(urljoin(base + "/", v))
                            except ET.ParseError:
                                pass
            except httpx.HTTPError as ex:
                logger.warning("F5 APM resource_list/info error: %s: %s", type(ex).__name__, ex)

            for path in ("/index.php", "/loginto.php", "/schulnetz/index.php", "/sal/index.php"):
                candidate_urls.append(f"{base}{path}")

            seen_urls: set[str] = set()
            for cand in candidate_urls:
                if cand in seen_urls or "/my.policy" in cand.lower():
                    continue
                seen_urls.add(cand)
                try:
                    probe = await _follow_sso(client, cand)
                except httpx.HTTPError:
                    continue
                logger.info(
                    "F5 APM probe %s -> %s (status=%s, cookies=%s)",
                    cand,
                    probe.url,
                    probe.status_code,
                    list(client.cookies.keys()),
                )
                probe_info = _extract_session_info(str(probe.url), probe.text) or {}
                if probe_info.get("id") and probe_info.get("transid"):
                    info = probe_info
                    parsed_probe = urlparse(str(probe.url))
                    path_dir = parsed_probe.path.rsplit("/", 1)[0]
                    schulnetz_base = f"{parsed_probe.scheme}://{parsed_probe.netloc}{path_dir}".rstrip("/")
                    logger.info(
                        "F5 APM discovered Schulnetz base=%s nav_urls=%s",
                        schulnetz_base,
                        probe_info.get("navigation_urls"),
                    )
                    break

        cookies = {c.name: c.value for c in client.cookies.jar if c.value}
        access_token, refresh_token = None, None
        # On F5 APM webtop portals (where Schulnetz lives under a sub-path like /seksi),
        # hitting /authorize.php can trigger an F5 logout/hangup redirect that invalidates
        # MRHSession server-side, so skip mobile OAuth when we already have a web session there.
        if schulnetz_base == origin or not (cookies.get("PHPSESSID") and info.get("id")):
            async with httpx.AsyncClient(
                headers=headers, cookies=cookies, follow_redirects=False, timeout=30.0, transport=transport
            ) as oauth_client:
                access_token, refresh_token = await _try_mobile_oauth(oauth_client, schulnetz_base)

    if not cookies.get("MRHSession") and not cookies.get("PHPSESSID") and not access_token:
        raise F5ApmLoginFailed("Signed in, but no portal session cookies were returned")

    return cookies, info, access_token, refresh_token, schulnetz_base
