"""Keep a locked copy of a recovery code in the user's own Google account.

The code is encrypted on this computer with a key made from the drive's PSID, then
stored in StowLock's private folder in the user's Google Drive. Opening it takes both
the Google account and the PSID. There is no StowLock server, and sign-in happens in
the browser, so StowLock never sees the Google password.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

from . import signin
from .opal import recovery


def _client(path=os.path.join(os.path.dirname(__file__), "google-client.json")):
    """The app's Google client, added when a release is packaged and never kept in the source.

    Google requires the secret of a desktop client but does not treat it as confidential
    once installed; PKCE protects the sign-in. Without the file the feature is turned off.
    """
    try:
        with open(path, encoding="utf-8") as file:
            found = json.load(file)["installed"]
        return str(found["client_id"]), str(found["client_secret"])
    except (OSError, ValueError, KeyError, TypeError):
        return "", ""


CLIENT_ID, CLIENT_SECRET = _client()
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/drive.appdata"  # only StowLock's own hidden folder


class GoogleError(Exception):
    pass


def available():
    """Only in a release that was packaged with a Google client."""
    return bool(CLIENT_ID)


# ---------- encryption ----------

def clean_psid(psid):
    code = "".join(c for c in psid.upper() if not c.isspace() and c != "-")
    if not re.fullmatch(r"[A-Z0-9]{32}", code):
        raise GoogleError("the PSID is 32 letters and numbers, printed on the drive's label")
    return code


def _key(psid, salt):
    return hashlib.scrypt(clean_psid(psid).encode(), salt=salt, n=2**15, r=8, p=1,
                          maxmem=2**26, dklen=32)


def _cipher(key):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise GoogleError("this needs python3-cryptography: sudo apt install python3-cryptography") from None
    return AESGCM(key)


def file_name(serial):
    """Different for each drive, without telling Google the serial number."""
    if not serial:
        raise GoogleError("this drive does not report a serial number")
    return f"recovery-{hashlib.sha256(serial.encode()).hexdigest()[:24]}.json"


def seal(code, psid, serial):
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    data = _cipher(_key(psid, salt)).encrypt(nonce, recovery.parse(code).encode(), file_name(serial).encode())
    parts = {"salt": salt, "nonce": nonce, "data": data}
    return json.dumps({"version": 1, **{k: base64.b64encode(v).decode() for k, v in parts.items()}}).encode()


def unseal(blob, psid, serial):
    clean_psid(psid)
    try:
        found = json.loads(blob)
        if found["version"] != 1:
            raise GoogleError("this recovery copy was made by a newer StowLock")
        salt, nonce, data = (base64.b64decode(found[k]) for k in ("salt", "nonce", "data"))
    except (ValueError, KeyError, TypeError):
        raise GoogleError("the copy in your Google account is damaged") from None
    cipher = _cipher(_key(psid, salt))
    from cryptography.exceptions import InvalidTag
    try:
        return cipher.decrypt(nonce, data, file_name(serial).encode()).decode()
    except (InvalidTag, ValueError):
        raise GoogleError("this PSID does not open the saved copy. Check it against the label") from None


# ---------- Google ----------

def _call(url, data=None, method=None, headers=None):
    request = urllib.request.Request(url, data, headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.read(1 << 20)
    except urllib.error.HTTPError as error:
        error.read()
        raise GoogleError(f"Google refused the request ({error.code}). Try again later") from None
    except (urllib.error.URLError, OSError):
        raise GoogleError("Google could not be reached. Check your internet connection") from None


def _json(raw):
    try:
        found = json.loads(raw)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise GoogleError("Google gave an answer StowLock does not understand")
    return found


class _Back(BaseHTTPRequestHandler):
    """Receives the browser when it returns from Google's sign-in page."""
    timeout = 5

    def do_GET(self):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        ours = hmac.compare_digest(query.get("state", "").encode(), self.server.state.encode()) \
            and ("code" in query or "error" in query)
        if ours:
            self.server.answer = query
        headers, body = signin.page("code" in query) if ours else ({"Content-Type": "text/plain"}, b"Not found")
        self.send_response(200 if ours else 404)
        for name, value in {**headers, "Content-Length": len(body), "Referrer-Policy": "no-referrer",
                            "X-Content-Type-Options": "nosniff"}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass  # the address holds a sign-in code


class Account:
    """One signed-in visit. The access is kept in memory only and never saved."""

    def __init__(self, open_browser=webbrowser.open, wait=300):
        if not CLIENT_ID:
            raise GoogleError("Google recovery is turned off in this version")
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(32)
        with HTTPServer(("127.0.0.1", 0), _Back) as server:
            server.state, server.answer, server.timeout = state, None, 0.5
            back = f"http://127.0.0.1:{server.server_port}"
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
            address = AUTH + "?" + urllib.parse.urlencode({
                "client_id": CLIENT_ID, "redirect_uri": back, "response_type": "code", "scope": SCOPE,
                "state": state, "code_challenge": challenge.decode(), "code_challenge_method": "S256",
                "prompt": "select_account"})
            if not open_browser(address):
                raise GoogleError("no web browser could be opened for signing in")
            end = time.monotonic() + wait
            while server.answer is None:
                if time.monotonic() > end:
                    raise GoogleError("signing in took too long")
                server.handle_request()
        if "code" not in server.answer:
            raise GoogleError("signing in to Google was cancelled")
        found = _json(_call(TOKEN, urllib.parse.urlencode({
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "code": server.answer["code"],
            "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": back}).encode()))
        if SCOPE not in str(found.get("scope", SCOPE)).split() or not found.get("access_token"):
            raise GoogleError("StowLock was not allowed to use its private folder. Sign in again and allow it")
        self.headers = {"Authorization": "Bearer " + found["access_token"]}

    def _find(self, name):
        query = urllib.parse.urlencode({"spaces": "appDataFolder", "q": f"name = '{name}'",
                                        "orderBy": "modifiedTime desc", "fields": "files(id)"})
        files = _json(_call(f"{API}/drive/v3/files?{query}", headers=self.headers)).get("files") or []
        return [urllib.parse.quote(f["id"], safe="") for f in files]

    def load(self, name):
        found = self._find(name)
        if not found:
            raise GoogleError("this Google account has no recovery copy for this drive")
        return _call(f"{API}/drive/v3/files/{found[0]}?alt=media", headers=self.headers)

    def save(self, name, blob):
        """Store a new copy, and only then remove older ones."""
        older, mark = self._find(name), secrets.token_hex(16)
        about = json.dumps({"name": name, "parents": ["appDataFolder"]}).encode()
        body = b"".join(b"--%s\r\nContent-Type: application/json\r\n\r\n%s\r\n" % (mark.encode(), part)
                        for part in (about, blob)) + b"--%s--" % mark.encode()
        made = _json(_call(f"{API}/upload/drive/v3/files?uploadType=multipart&fields=id", body, "POST",
                           {**self.headers, "Content-Type": f"multipart/related; boundary={mark}"})).get("id")
        if not made or _call(f"{API}/drive/v3/files/{urllib.parse.quote(made, safe='')}?alt=media",
                             headers=self.headers) != blob:
            raise GoogleError("the copy did not arrive safely in your Google account")
        self._delete(older)

    def remove(self, name):
        found = self._find(name)
        self._delete(found)
        return bool(found)

    def _delete(self, files):
        for one in files:
            _call(f"{API}/drive/v3/files/{one}", method="DELETE", headers=self.headers)


def save(code, psid, serial, **how):
    blob = seal(code, psid, serial)  # finds typing mistakes before the browser opens
    Account(**how).save(file_name(serial), blob)


def fetch(psid, serial, **how):
    """The recovery code from the signed-in account."""
    clean_psid(psid)
    return unseal(Account(**how).load(file_name(serial)), psid, serial)


def forget(serial, **how):
    return Account(**how).remove(file_name(serial))
