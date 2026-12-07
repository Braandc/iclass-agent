"""Log in to the real TKU iClass (TronClass) through the school SSO, the same way the browser does.

Flow (observed from the public login page):
  1. GET  sso.tku.edu.tw/NEAI/logineb.jsp?myurl=<keycloak auth url>   -> form + JSESSIONID
  2. POST /NEAI/ImageValidate outType=1, then outType=2              -> the page fills the hidden 驗證碼 with this
  3. POST the form (username, password, vidcode, hidden fields) to /NEAI/login2.do?action=EAI
  4. follow redirects: Keycloak -> https://iclass.tku.edu.tw/login?code=... -> iClass session cookie

Credentials come ONLY from .env (ICLASS_USERNAME / ICLASS_PASSWORD) and are never logged or stored.
Alternative if the automated login stops working: log in in your browser and put the cookie value
in .env as ICLASS_SESSION=... (Developer Tools -> Application -> Cookies -> iclass.tku.edu.tw -> "session").
"""

import html
import os
import re
from urllib.parse import urljoin

import requests

from agent.config import ROOT

ICLASS = "https://iclass.tku.edu.tw"
SSO_PAGE = "https://sso.tku.edu.tw/NEAI/logineb.jsp"
KEYCLOAK_AUTH = ("https://sso.tku.edu.tw/auth/realms/TKU/protocol/openid-connect/auth?client_id=pdsiclass"
                 "&response_type=code&redirect_uri=https%3A//iclass.tku.edu.tw/login&state=L2lwb3J0YWw="
                 "&scope=openid,public_profile,email")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"


# Raised when the TKU login fails (wrong password, captcha problem, page changed...).
class LoginError(RuntimeError):
    pass


# Some SSO pages redirect with JavaScript/auto-submitting forms; requests can't run JS, so we follow them by hand.
def _follow_client_side_redirects(s: requests.Session, r: requests.Response, max_hops: int = 8) -> requests.Response:
    """Some SSO steps redirect with an auto-submitting form or JavaScript instead of HTTP 302."""
    for _ in range(max_hops):
        if r.url.startswith(ICLASS):
            return r
        body = r.text
        form = re.search(r'<form[^>]*action="([^"]+)"[^>]*>(.*?)</form>', body, re.S | re.I)
        if form and re.search(r"\.submit\(\)|onload", body, re.I):
            fields = dict(re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', form.group(2), re.I))
            r = s.post(urljoin(r.url, html.unescape(form.group(1))), data=fields, allow_redirects=True)
            continue
        js = re.search(r"""(?:location\.href|location\.replace\(|window\.location)\s*=?\s*['"]([^'"]+)['"]""", body)
        meta = re.search(r'http-equiv="refresh"[^>]*url=([^"]+)"', body, re.I)
        target = js.group(1) if js else (meta.group(1) if meta else None)
        if not target:
            return r
        r = s.get(urljoin(r.url, html.unescape(target)), allow_redirects=True)
    return r


# Log in like a browser: TKU SSO form (with its image code) -> Keycloak -> iclass.tku.edu.tw.
# Returns a requests.Session holding the iClass login cookie. Credentials come only from .env.
def login(username: str | None = None, password: str | None = None) -> requests.Session:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    s = requests.Session()
    s.headers["User-Agent"] = UA

    cookie = os.getenv("ICLASS_SESSION")
    if cookie:  # manual fallback: cookie copied from a logged-in browser
        s.cookies.set("session", cookie, domain="iclass.tku.edu.tw")
        return s

    username = username or os.getenv("ICLASS_USERNAME")
    password = password or os.getenv("ICLASS_PASSWORD")
    if not username or not password:
        raise LoginError("Put ICLASS_USERNAME and ICLASS_PASSWORD (or ICLASS_SESSION) in the .env file.")

    page = s.get(SSO_PAGE, params={"myurl": KEYCLOAK_AUTH}, timeout=20)
    m = re.search(r'<form name="eaiForm"[^>]*action="([^"]+)"', page.text)
    if not m:
        raise LoginError("The SSO login page has changed (login form not found).")
    action = urljoin(page.url, html.unescape(m.group(1)))
    hidden = dict(re.findall(r'<input type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', page.text))
    hidden = {k: html.unescape(v) for k, v in hidden.items()}

    validate = urljoin(page.url, "./ImageValidate")
    s.headers["Referer"] = page.url
    s.get(validate, timeout=20)  # loading the (hidden) image is what creates the code in the server session
    s.post(validate, data={"outType": 1}, timeout=20)
    vidcode = s.post(validate, data={"outType": 2}, timeout=20).text.strip()

    r = s.post(action, data=hidden | {"username": username, "password": password, "vidcode": vidcode,
                                      "loginbtn": "登入"}, allow_redirects=True, timeout=30)
    r = _follow_client_side_redirects(s, r)
    if not r.url.startswith(ICLASS) and "login2.do" not in r.url:
        # SSO login succeeded but landed on the school homepage: now ask Keycloak for iClass again,
        # which recognises the fresh SSO session and redirects to iClass with a login code.
        r = _follow_client_side_redirects(s, s.get(KEYCLOAK_AUTH, allow_redirects=True, timeout=30))

    if not r.url.startswith(ICLASS):
        msg = re.search(r'<font color="red"[^>]*>\s*([^<]{2,120}?)\s*</font>', r.text)
        raise LoginError("Login did not reach iClass" + (f": {msg.group(1)}" if msg else
                         f" (stopped at {r.url.split('?')[0]})."))
    return s


# Make one cheap API call to confirm the session still works.
def check(s: requests.Session) -> dict:
    """Confirms the session works; returns the iClass profile."""
    r = s.get(f"{ICLASS}/api/profile", timeout=20)
    if r.status_code != 200:
        raise LoginError(f"Logged in, but /api/profile returned {r.status_code}.")
    return r.json()
