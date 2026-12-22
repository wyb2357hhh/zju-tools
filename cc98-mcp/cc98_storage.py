"""Windows current-user DPAPI storage. Hold locked() for a full refresh transaction."""

import ctypes as ct
from ctypes import wintypes as wt
from contextlib import contextmanager
from contextvars import ContextVar
import errno
import json
import msvcrt
import os
from pathlib import Path
import tempfile
import time


_ROOT = Path(os.environ["LOCALAPPDATA"]) / "CC98-Codex"
_SLOT = ContextVar("cc98_slot", default=1)


@contextmanager
def account(number):
    """Select a local OAuth slot without changing the default grant."""
    if type(number) is not int or not 1 <= number <= 99:
        raise ValueError("账号序号应在 1 到 99 之间。")
    token = _SLOT.set(number)
    try:
        yield
    finally:
        _SLOT.reset(token)


def session_file():
    n = _SLOT.get()
    return _ROOT / ("session.dpapi" if n == 1 else f"session-{n}.dpapi")


def accounts():
    for n in range(1, 100):
        with account(n):
            present = session_file().is_file()
        if present:
            yield n


_LOCK_TIMEOUT = 30.0
_UI_FORBIDDEN = 0x01  # CRYPTPROTECT_UI_FORBIDDEN, current user only


class _Blob(ct.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ct.c_void_p)]


_crypt = ct.WinDLL("crypt32.dll", use_last_error=True)
_kernel = ct.WinDLL("kernel32.dll", use_last_error=True)
_blob_p = ct.POINTER(_Blob)
for _func, _desc in ((_crypt.CryptProtectData, wt.LPCWSTR),
                     (_crypt.CryptUnprotectData, ct.POINTER(wt.LPWSTR))):
    _func.argtypes = [_blob_p, _desc, _blob_p, ct.c_void_p, ct.c_void_p,
                      wt.DWORD, _blob_p]
    _func.restype = wt.BOOL
_kernel.LocalFree.argtypes = [ct.c_void_p]
_kernel.LocalFree.restype = ct.c_void_p


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    action = _crypt.CryptProtectData if protect else _crypt.CryptUnprotectData
    buf = ct.create_string_buffer(data)
    source = _Blob(len(data), ct.addressof(buf))
    result = _Blob()
    try:
        if not action(ct.byref(source), None, None, None, None, _UI_FORBIDDEN,
                      ct.byref(result)):
            raise ct.WinError(ct.get_last_error())
        return ct.string_at(result.pbData, result.cbData)
    finally:
        ct.memset(source.pbData, 0, source.cbData)
        if result.pbData:
            ct.memset(result.pbData, 0, result.cbData)
            _kernel.LocalFree(result.pbData)


@contextmanager
def locked():
    """Serialize reads, token rotation and writes across local MCP processes."""
    _ROOT.mkdir(parents=True, exist_ok=True)
    # A Windows range lock can extend beyond EOF. Never delete the lock file.
    with (_ROOT / "session.lock").open("a+b") as handle:
        handle.seek(0)
        deadline = time.monotonic() + _LOCK_TIMEOUT
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for CC98 session lock") from exc
                time.sleep(min(0.05, remaining))
        try:
            yield
        finally:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def load() -> dict | None:
    """Return None only for a missing session. Never silently drop corrupt data."""
    try:
        encrypted = session_file().read_bytes()
    except FileNotFoundError:
        return None
    session = json.loads(_dpapi(encrypted, protect=False))
    if not isinstance(session, dict):
        raise ValueError("Invalid CC98 session format")
    return session


def save(session: dict) -> None:
    """Protect before writing, then atomically replace on the same volume."""
    if not isinstance(session, dict):
        raise TypeError("CC98 session must be a dict")
    raw = json.dumps(session, ensure_ascii=False, allow_nan=False).encode("utf-8")
    encrypted = _dpapi(raw, protect=True)
    tmp = tempfile.NamedTemporaryFile(dir=_ROOT, prefix="session-", delete=False)
    try:
        with tmp:
            tmp.write(encrypted)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, session_file())
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def clear() -> None:
    """Remove only this integration's local session."""
    session_file().unlink(missing_ok=True)
