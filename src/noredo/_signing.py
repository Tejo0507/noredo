from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import secrets
import sys
import threading
import warnings
from pathlib import Path

KEY_BYTES = 32

_lock = threading.Lock()
_key: bytes | None = None
_key_source: str | None = None


def config_dir() -> Path:
    platform: str = sys.platform
    if platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "noredo"
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "noredo"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "noredo"


def _load_or_create(path: Path) -> bytes:
    existing = _read(path)
    if existing is not None:
        return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(secrets.token_bytes(KEY_BYTES))
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(tmp, path)
        except OSError:
            if _read(path) is None:
                os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    created = _read(path)
    if created is None:
        raise OSError("the key file can't be read back")
    return created


def _read(path: Path) -> bytes | None:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    if len(data) < KEY_BYTES:
        return None
    if os.name == "posix" and path.stat().st_mode & 0o077:
        with contextlib.suppress(OSError):
            path.chmod(0o600)
    return data


def key() -> bytes:
    global _key, _key_source
    env = os.environ.get("NOREDO_KEY")
    if env:
        return hashlib.sha256(env.encode()).digest()
    with _lock:
        if _key is None:
            path = config_dir() / "key"
            try:
                _key = _load_or_create(path)
                _key_source = str(path)
            except OSError as exc:
                warnings.warn(
                    f"noredo: can't keep a signing key in {path} ({exc}). Cached results from this run will "
                    "be ignored by later runs. Set NOREDO_KEY to any secret string to fix this.",
                    stacklevel=4,
                )
                _key = secrets.token_bytes(KEY_BYTES)
                _key_source = "memory"
        return _key


def sign(*parts: str | bytes) -> bytes:
    mac = hmac.new(key(), digestmod=hashlib.sha256)
    for part in parts:
        data = part.encode() if isinstance(part, str) else part
        mac.update(len(data).to_bytes(8, "big"))
        mac.update(data)
    return mac.digest()


def verify(signature: bytes | None, *parts: str | bytes) -> bool:
    if not signature:
        return False
    return hmac.compare_digest(signature, sign(*parts))


def reset_for_tests() -> None:
    global _key, _key_source
    with _lock:
        _key = None
        _key_source = None
