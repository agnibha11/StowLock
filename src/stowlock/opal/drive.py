# The sequence of sessions and method calls follows Seagate's TCGstorageAPI
# (TCGstorageAPI/tcgapi.py), Copyright (c) 2020 Seagate Technology LLC and/or
# its Affiliates, Apache License 2.0; see LICENSES/Apache-2.0-TCGstorageAPI.md.
"""Password operations on a TCG Opal 2 self-encrypting drive."""
import re
import time

from . import protocol as p
from . import recovery
from .protocol import Named, ProtocolError, Uid
from .transport import TransportError

MAX_PASSWORD = 32


class SecurityError(Exception):
    pass


class WrongPassword(SecurityError):
    def __init__(self):
        super().__init__("the drive did not accept this password. Drives allow only a few wrong "
                         "attempts before they must be unplugged")


def password_bytes(password):
    raw = password.encode("utf-8")
    if not raw:
        raise SecurityError("the password is empty")
    if len(raw) > MAX_PASSWORD:
        raise SecurityError(f"the password is too long; the drive accepts at most {MAX_PASSWORD} bytes")
    return raw


def sid_bytes(sid):
    """The secure code on a Seagate or LaCie label: the first 8 characters of the PSID."""
    sid = sid.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{8}", sid):
        raise SecurityError("the secure code (SID) is 8 letters and numbers, printed on the drive's label")
    return sid.encode()


def _code_bytes(code):
    try:
        return recovery.parse(code).encode()
    except ValueError as error:
        raise SecurityError(str(error)) from None


class Session:
    _next_host = 100

    def __init__(self, transport, com_id, sp, timeout=15):
        self.transport, self.com_id, self.timeout = transport, com_id, timeout
        self.tper = self.sequence = 0
        self.ended = False
        Session._next_host += 1
        self.host = Session._next_host
        # Starting a session is itself sent outside any session.
        answer = self._exchange(p.call(p.SESSION_MANAGER, p.START_SESSION,
                                       [self.host, Uid(sp), 1]), 0, 0)
        if len(answer) < 4 or answer[0] != ("token", p.CALL):
            self._check(answer)
            raise ProtocolError("the drive did not open a session")
        args = answer[3]
        if int.from_bytes(answer[2], "big") != p.SYNC_SESSION or not isinstance(args, list) \
                or len(args) < 2 or args[0] != self.host:
            self._check(answer)
            raise ProtocolError("the drive did not open a session")
        self._check(answer)
        self.tper = args[1]

    def _exchange(self, payload, tper=None, host=None):
        tper = self.tper if tper is None else tper
        host = self.host if host is None else host
        self.sequence += 1
        self.transport.send(self.com_id, p.pack(self.com_id, tper, host, self.sequence, payload))
        deadline, size, answer = time.monotonic() + self.timeout, 2048, b""
        while time.monotonic() < deadline:
            part, outstanding = p.unpack(self.transport.receive(self.com_id, size), self.com_id)
            answer += part
            if outstanding > size:
                size = min(-(-outstanding // 512) * 512, 1 << 16)
            elif answer and not outstanding:
                return p.decode(answer)
            elif not part:
                time.sleep(0.01)
        raise ProtocolError("the drive did not answer in time")

    @staticmethod
    def _check(answer):
        try:
            status = answer[answer.index(("token", p.END_DATA)) + 1][0]
        except (ValueError, IndexError, TypeError):
            raise ProtocolError("the drive sent an answer without a status") from None
        if status:
            raise SecurityError(p.STATUS.get(status, f"the drive returned error {status}"))

    def invoke(self, target, method, args=()):
        answer = self._exchange(p.call(target, method, args))
        self._check(answer)
        return answer[0]

    def authenticate(self, authority, secret):
        if self.invoke(p.THIS_SP, p.AUTHENTICATE, [Uid(authority), Named(0, secret)]) != [1]:
            raise WrongPassword()

    def authenticate_any(self, authority, secrets):
        """The first secret that is accepted, or None. Each wrong one uses up a try."""
        for secret in dict.fromkeys(secrets):
            try:
                self.authenticate(authority, secret)
                return secret
            except WrongPassword:
                pass
        return None

    def get(self, target, first, last):
        rows = self.invoke(target, p.GET, [[Named(3, first), Named(4, last)]])
        try:
            return {pair[0]: pair[1] for pair in rows[0]}
        except (IndexError, TypeError):
            raise ProtocolError("the drive sent an unexpected table") from None

    def set(self, target, values):
        self.invoke(target, p.SET, [Named(1, [Named(k, v) for k, v in values.items()])])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.ended:
            return
        try:
            self._exchange(bytes([p.END_SESSION]))
        except Exception:
            pass  # the drive drops idle sessions by itself


READ_ENABLED, WRITE_ENABLED, READ_LOCKED, WRITE_LOCKED, LOCK_ON_RESET = 5, 6, 7, 8, 9
PIN_COLUMN = 3
AUTHORITY_ENABLED = 5
MBR_DONE = 2


class OpalDrive:
    range = p.GLOBAL_RANGE  # the whole drive

    def __init__(self, transport):
        self.transport = transport
        self.info = {}
        self.refresh()

    def refresh(self):
        data = self.transport.discover()
        self.info = p.parse_discovery(data or b"")
        self.info["supported"] = self.info["opal2"] and self.info["locking_supported"]
        return self.info

    def _session(self, sp, timeout=15):
        if not self.info["supported"]:
            raise SecurityError("this drive does not offer password security that StowLock can use")
        return Session(self.transport, self.info["com_id"], sp, timeout)

    def _need_enabled(self):
        if not self.info["locking_enabled"]:
            raise SecurityError("password security is not turned on for this drive")

    def _set_lock(self, password, locked):
        self._need_enabled()
        secret = password_bytes(password)
        with self._session(p.LOCKING_SP) as session:
            session.authenticate(p.ADMIN1, secret)
            session.set(self.range, {READ_LOCKED: int(locked), WRITE_LOCKED: int(locked)})
            if not locked and self.info["mbr_enabled"]:
                # Otherwise the drive keeps showing its small unlock-tool disk.
                session.set(p.MBR_CONTROL, {MBR_DONE: 1})
        return self.refresh()

    def unlock(self, password):
        return self._set_lock(password, False)

    def lock(self, password):
        return self._set_lock(password, True)

    def _msid(self):
        """The public factory password, which every drive tells to anyone who asks."""
        with self._session(p.ADMIN_SP) as session:
            msid = session.get(p.PIN_MSID, PIN_COLUMN, PIN_COLUMN).get(PIN_COLUMN)
        if not isinstance(msid, bytes) or not msid:
            raise SecurityError("the drive did not give its factory password")
        return msid

    def enable(self, password, sid=""):
        """Set a first password. Data on the drive is kept.

        Some drives leave the factory with the public MSID as owner password, others
        with a secret one on the label. An interrupted try can be repeated with the
        same password, so that one is accepted as well. On a drive that other software
        set up with a plain owner password, sid may be that password.
        """
        secret = password_bytes(password)
        if self.info["locked"]:
            raise SecurityError("password security is already turned on for this drive")
        known = [secret]
        if self.info["locking_enabled"]:
            known = ([password_bytes(sid)] if sid else []) + [secret, self._msid()]  # the last is from disable()
        else:
            self._activate(secret, sid_bytes(sid) if sid else self._msid(), bool(sid))
        with self._session(p.LOCKING_SP) as session:
            found = session.authenticate_any(p.ADMIN1, known)
            if found is None:
                raise SecurityError(
                    "the drive did not accept this secure code. If other software, such as Seagate Toolkit, set up "
                    "a password on this drive, StowLock cannot take it over without a factory reset, which erases "
                    "everything" if sid else "password security is already turned on for this drive. If other "
                    "software, such as Seagate Toolkit, set it up, StowLock cannot take it over, even after the "
                    "password is turned off there. Keep using that software, or factory reset the drive with its "
                    "PSID, which erases everything")
            if found != secret:
                session.set(p.PIN_ADMIN1, {PIN_COLUMN: secret})
        if sid and found != self._msid():
            with self._session(p.ADMIN_SP) as session:  # the owner password, which cannot open the files
                if session.authenticate_any(p.SID, [found, secret]) == found != secret:
                    session.set(p.PIN_SID, {PIN_COLUMN: secret})
        with self._session(p.LOCKING_SP) as session:
            session.authenticate(p.ADMIN1, secret)
            session.set(self.range, {READ_ENABLED: 1, WRITE_ENABLED: 1, READ_LOCKED: 0,
                                         WRITE_LOCKED: 0, LOCK_ON_RESET: [0]})
        return self.refresh()

    def _activate(self, secret, factory, from_label):
        """Take ownership and switch on the locking part, which copies the owner password."""
        with self._session(p.ADMIN_SP) as session:
            found = session.authenticate_any(p.SID, [factory, secret])
            if found is None:
                raise SecurityError(
                    "the drive did not accept this secure code (SID). Check capital and small letters, "
                    "unplug the drive and try again. If another tool has set a password before, the "
                    "drive expects that one" if from_label else
                    "this drive needs the secure code (SID) from its label, or already has an owner "
                    "password set by another tool")
            if found != secret:
                session.set(p.PIN_SID, {PIN_COLUMN: secret})
        try:
            with self._session(p.ADMIN_SP, 60) as session:
                session.authenticate(p.SID, secret)
                session.invoke(p.LOCKING_SP, p.ACTIVATE)
        except Exception as error:
            try:
                if not self.refresh()["locking_enabled"] and found == factory:
                    with self._session(p.ADMIN_SP) as session:
                        session.authenticate(p.SID, secret)
                        session.set(p.PIN_SID, {PIN_COLUMN: factory})
            except (SecurityError, ProtocolError, TransportError):
                raise SecurityError("the password was not set and your files are unchanged. Unplug the drive, "
                                    "plug it in and try again with the same password") from error
            raise
        self.refresh()

    def change_password(self, old, new):
        self._need_enabled()
        before, after = password_bytes(old), password_bytes(new)
        lost = ("the connection was lost while the password was being changed. Unplug the drive, plug it "
                "in and try the new password. If it is not accepted, the old one still works")
        with self._session(p.LOCKING_SP) as session:
            session.authenticate(p.ADMIN1, before)
            try:
                session.set(p.PIN_ADMIN1, {PIN_COLUMN: after})
            except (ProtocolError, TransportError) as error:
                raise SecurityError(lost) from error
        try:
            with self._session(p.ADMIN_SP) as session:
                session.authenticate(p.SID, before)
                session.set(p.PIN_SID, {PIN_COLUMN: after})
        except WrongPassword:
            pass  # after recover() the owner password differs; it cannot open the files
        except Exception as error:
            try:
                with self._session(p.LOCKING_SP) as session:
                    session.authenticate(p.ADMIN1, after)
                    session.set(p.PIN_ADMIN1, {PIN_COLUMN: before})
            except (SecurityError, ProtocolError, TransportError):
                raise SecurityError(lost) from error
            raise SecurityError("the password was not changed; the old one still works") from error
        return self.refresh()

    def add_recovery(self, password, code):
        """Let a recovery code unlock the drive too. Replaces any earlier code.

        Uses Admin2, which every Opal 2 drive has and which starts switched off.
        """
        self._need_enabled()
        secret = _code_bytes(code)
        with self._session(p.LOCKING_SP) as session:
            session.authenticate(p.ADMIN1, password_bytes(password))
        try:
            with self._session(p.LOCKING_SP) as session:
                session.authenticate(p.ADMIN1, password_bytes(password))
                session.set(p.PIN_ADMIN2, {PIN_COLUMN: secret})
                session.set(p.ADMIN2, {AUTHORITY_ENABLED: 1})
            with self._session(p.LOCKING_SP) as session:
                session.authenticate(p.ADMIN2, secret)
        except Exception as error:
            raise SecurityError("the drive did not accept the recovery code, so do not rely on it "
                                "or on an older one. Your password still works. Create a new code") from error
        return self.refresh()

    def recover(self, code, new):
        """Forgotten password: unlock with the recovery code and set a new password."""
        self._need_enabled()
        secret, after = _code_bytes(code), password_bytes(new)
        with self._session(p.LOCKING_SP) as session:
            try:
                session.authenticate(p.ADMIN2, secret)
            except WrongPassword:
                raise SecurityError("the drive did not accept this recovery code. It may belong to "
                                    "another drive, or a newer code replaced it") from None
            # Unlock first, so the files are reachable even if the next step fails.
            session.set(self.range, {READ_LOCKED: 0, WRITE_LOCKED: 0})
            if self.info["mbr_enabled"]:
                session.set(p.MBR_CONTROL, {MBR_DONE: 1})
            try:
                session.set(p.PIN_ADMIN1, {PIN_COLUMN: after})
            except (SecurityError, ProtocolError, TransportError) as error:
                raise SecurityError("the drive is unlocked, but the new password was not set. Copy "
                                    "your files now, keep the recovery code and use it to try again") from error
        return self.refresh()

    def erase(self, psid):
        """Factory reset with the code printed on the drive. Destroys all data."""
        secret = password_bytes("".join(psid.split()).replace("-", "").upper())
        with self._session(p.ADMIN_SP) as session:
            try:
                session.authenticate(p.PSID, secret)
            except WrongPassword:
                raise SecurityError("the drive did not accept this PSID, so nothing was erased. "
                                    "Check it against the label") from None
            session.timeout = 120
            session.invoke(p.ADMIN_SP, p.REVERT)
            session.ended = True  # the drive closes the session itself
        return self.refresh()

    def disable(self, password):
        """Stop asking for a password. Data and the owner password stay.

        The locking part stays switched on, because switching it off can erase the drive.
        Its password goes back to the public one, so that enable() can set a new one.
        """
        self._need_enabled()
        if self.info["mbr_enabled"]:
            raise SecurityError("this drive has an unlock tool installed by other software. "
                                "Turn security off with that software")
        secret, msid = password_bytes(password), self._msid()
        with self._session(p.LOCKING_SP) as session:
            session.authenticate(p.ADMIN1, secret)
            session.set(self.range, {READ_LOCKED: 0, WRITE_LOCKED: 0,
                                         READ_ENABLED: 0, WRITE_ENABLED: 0})
            session.set(p.ADMIN2, {AUTHORITY_ENABLED: 0})
            session.set(p.PIN_ADMIN1, {PIN_COLUMN: msid})
        self.refresh()["turned_off"] = True  # the drive itself keeps reporting "enabled"
        return self.info
