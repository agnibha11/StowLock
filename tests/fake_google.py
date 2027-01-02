"""A stand-in for Google's sign-in and Drive, strict about what StowLock sends."""
import base64
import hashlib
import json
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer


class FakeGoogle:
    def __init__(self, google, patch):
        self.files, self.deny, self.damage, self.calls, self.number, self.pages = {}, False, False, [], 0, []
        self.challenge = self.back = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                code, answer = outer.answer(self.command, self.path, self.headers, body)
                self.send_response(code)
                self.end_headers()
                self.wfile.write(answer)
            do_GET = do_POST = do_DELETE = handle_any

            def log_message(self, *_):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_port}"
        for name, value in (("CLIENT_ID", "client"), ("CLIENT_SECRET", "s"), ("TOKEN", base + "/token"), ("API", base)):
            patch(google, name, value)

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def browser(self, address):
        """The user signing in."""
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(address).query))
        assert address.startswith("https://accounts.google.com/") and asked["code_challenge_method"] == "S256"
        assert asked["scope"].endswith("/drive.appdata") and asked["redirect_uri"].startswith("http://127.0.0.1:")
        self.challenge, self.back = asked["code_challenge"], asked["redirect_uri"]

        def visit():
            for query in ({"state": "forged", "code": "evil"}, {"state": asked["state"], **(
                    {"error": "access_denied"} if self.deny else {"code": "good"})}):
                try:
                    came = urllib.request.urlopen(f"{self.back}/?{urllib.parse.urlencode(query)}", timeout=5)
                except urllib.error.HTTPError as error:
                    assert error.code == 404 and query["state"] == "forged"
                    came = error
                self.pages.append((came.getcode(), came.headers, came.read().decode()))
        self.visit = threading.Thread(target=visit, daemon=True)
        self.visit.start()
        return True

    def answer(self, method, path, headers, body):
        url = urllib.parse.urlsplit(path)
        query = dict(urllib.parse.parse_qsl(url.query))
        self.calls.append((method, url.path))
        if url.path == "/token":
            sent = dict(urllib.parse.parse_qsl(body.decode()))
            digest = base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest()).rstrip(b"=")
            good = sent["code"] == "good" and digest.decode() == self.challenge and sent["redirect_uri"] == self.back
            return (200, b'{"access_token": "T"}') if good else (400, b"{}")
        if headers.get("Authorization") != "Bearer T":
            return 401, b"{}"
        if method == "POST":
            mark = headers["Content-Type"].split("boundary=")[1].encode()
            about, blob = (p.split(b"\r\n\r\n", 1)[1][:-2] for p in body.split(b"--" + mark)[1:3])
            assert json.loads(about)["parents"] == ["appDataFolder"]
            self.number += 1
            self.files[str(self.number)] = (json.loads(about)["name"], b"{}" if self.damage else blob)
            return 200, json.dumps({"id": str(self.number)}).encode()
        one = url.path.rpartition("/")[2]
        if method == "DELETE":
            del self.files[one]
            return 204, b""
        if one == "files":
            assert query["spaces"] == "appDataFolder"
            found = [i for i, (name, _) in self.files.items() if query["q"] == f"name = '{name}'"]
            return 200, json.dumps({"files": [{"id": i} for i in reversed(found)]}).encode()
        return 200, self.files[one][1]
