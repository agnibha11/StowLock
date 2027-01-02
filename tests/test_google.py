import json

import pytest
from fake_google import FakeGoogle

from stowlock import cli, drives, google, security
from stowlock.opal import recovery

pytest.importorskip("cryptography")
PSID = "ABCD1234EFGH5678JKLM9012NPQR3456"


@pytest.fixture
def account(monkeypatch):
    fake = FakeGoogle(google, monkeypatch.setattr)
    yield fake
    fake.close()


def test_not_offered_without_a_google_client(monkeypatch, capsys):
    monkeypatch.setattr(google.webbrowser, "open", lambda *_: pytest.fail("the browser must not open"))
    assert not google.CLIENT_ID and not google.available()
    for action in ("google-save", "google-recover", "google-delete"):
        assert cli.main(["security", action, "--device", "/dev/sdx"]) != 0
        assert "not part of this version" in capsys.readouterr().err
    with pytest.raises(google.GoogleError, match="turned off"):
        google.Account()
    monkeypatch.setattr(google, "CLIENT_ID", "client")
    assert google.available()


def test_the_client_comes_from_the_package(tmp_path):
    path = tmp_path / "google-client.json"
    assert google._client(str(path)) == ("", "")
    for bad in ("", "[]", '{"web": {}}', '{"installed": {"client_id": "a"}}', '{"installed": 1}'):
        path.write_text(bad)
        assert google._client(str(path)) == ("", "")
    path.write_text('{"installed": {"client_id": "a", "client_secret": "b"}}')
    assert google._client(str(path)) == ("a", "b")


def test_the_copy_needs_the_psid_and_the_drive():
    code = recovery.new()
    blob = google.seal(code, PSID, "S-1")
    assert google.seal(code, PSID, "S-1") != blob
    assert google.unseal(blob, "abcd-1234 efgh5678jklm9012npqr3456", "S-1") == recovery.parse(code)
    for secret in (code, recovery.parse(code), PSID, "S-1"):
        assert secret.encode() not in blob
    assert "S-1" not in google.file_name("S-1") and google.file_name("S-1") != google.file_name("S-2")
    changed = {**json.loads(blob), "data": json.loads(google.seal(code, PSID, "S-1"))["data"]}
    for data, psid, serial in ((blob, PSID[:-1] + "7", "S-1"), (blob, PSID, "S-2"), (blob, "short", "S-1"),
                               (json.dumps(changed), PSID, "S-1"), (b"{}", PSID, "S-1"), (b"[]", PSID, "S-1"),
                               (b"\xff", PSID, "S-1"), (b'{"version": 2}', PSID, "S-1")):
        with pytest.raises(google.GoogleError):
            google.unseal(data, psid, serial)
    with pytest.raises(google.GoogleError, match="serial"):
        google.file_name("")


def test_save_recover_and_delete(account):
    how = {"open_browser": account.browser}
    first, second = recovery.new(), recovery.new()
    google.save(first, PSID, "S-1", **how)
    google.save(first, PSID, "S-2", **how)
    google.save(second, PSID, "S-1", **how)
    assert len(account.files) == 2  # the older copy of this drive is replaced
    assert google.fetch(PSID, "S-1", **how) == recovery.parse(second)
    assert google.forget("S-1", **how) and not google.forget("S-1", **how)
    with pytest.raises(google.GoogleError, match="no recovery copy"):
        google.fetch(PSID, "S-1", **how)
    assert google.fetch(PSID, "S-2", **how) == recovery.parse(first)


def test_a_failed_save_keeps_the_older_copy(account):
    how = {"open_browser": account.browser}
    code = recovery.new()
    google.save(code, PSID, "S-1", **how)
    account.damage = True
    with pytest.raises(google.GoogleError, match="safely"):
        google.save(recovery.new(), PSID, "S-1", **how)
    assert account.files["1"] and not any(method == "DELETE" for method, _ in account.calls)


def test_the_page_after_signing_in(account):
    """It looks like StowLock, and nothing from the address gets into it."""
    for deny, title in ((False, "You are signed in"), (True, "Sign-in cancelled")):
        account.deny = deny
        try:
            google.Account(open_browser=account.browser)
        except google.GoogleError as error:
            assert deny and "cancelled" in str(error)
        account.visit.join(5)
        (status, head, page), forged = account.pages.pop(), account.pages.pop()
        assert status == 200 and head["Content-Type"] == "text/html; charset=utf-8"
        assert title in page and "prefers-color-scheme: dark" in page
        assert int(head["Content-Length"]) == len(page.encode()) and head["Referrer-Policy"] == "no-referrer"
        assert head["Cache-Control"] == "no-store" and head["Content-Security-Policy"].startswith("default-src 'none'")
        assert "good" not in page and "access_denied" not in page and "http" not in page
        assert forged[0] == 404 and forged[2] == "Not found"


def test_sign_in_problems(account, monkeypatch):
    opened = []
    for code, psid in (("AAAAA", PSID), (recovery.new(), "1234")):
        with pytest.raises((ValueError, google.GoogleError)):
            google.save(code, psid, "S-1", open_browser=opened.append)
    assert not opened  # typing mistakes are found before signing in
    with pytest.raises(google.GoogleError, match="browser"):
        google.Account(lambda _: False)
    with pytest.raises(google.GoogleError, match="too long"):
        google.Account(lambda _: True, wait=0.1)
    account.deny = True
    with pytest.raises(google.GoogleError, match="cancelled"):
        google.Account(account.browser)
    account.deny = False
    monkeypatch.setattr(google, "TOKEN", "http://127.0.0.1:9/token")
    with pytest.raises(google.GoogleError, match="internet"):
        google.Account(account.browser)


def test_from_the_command_line(account, monkeypatch, capsys):
    monkeypatch.setattr(google, "available", lambda: True)
    monkeypatch.setattr(google.Account.__init__, "__defaults__", (account.browser, 5))
    monkeypatch.setattr(drives, "external", lambda: [drives.Drive("/dev/sdx", "One Touch", "S-1", 1, True)])
    code, sent = recovery.new(), []
    monkeypatch.setattr(cli, "read_password", lambda *_: code)
    typed = iter([PSID, PSID[:-1] + "7", PSID, PSID, PSID])
    monkeypatch.setattr(cli, "ask", lambda *_: next(typed))
    monkeypatch.setattr(cli, "new_password", lambda: "new one")
    monkeypatch.setattr(security, "request", lambda *a, **k: sent.append((a, k)) or dict(
        supported=True, locking_enabled=True, locked=False, tested=True))
    command = ["security", "google-save", "--device", "/dev/sdx"]
    assert cli.main(command) != 0 and not account.files
    assert not cli.main(command) and len(account.files) == 1
    assert not cli.main(["security", "google-recover", "--device", "/dev/sdx"])
    assert sent == [(("recover", "/dev/sdx"), {
        "serial": "S-1", "recovery_code": recovery.parse(code), "new_password": "new one"})]
    assert not cli.main(["security", "google-delete", "--device", "/dev/sdx"]) and not account.files
    shown = capsys.readouterr()
    assert recovery.parse(code) not in shown.out + shown.err
