"""Lightweight, zero-hang Docker healthcheck for Celery worker and beat containers.

Avoids booting a full Django/Celery interpreter via ``celery inspect ping`` on
every health probe, which can exhaust tight container memory limits or wedge
inside containerd shims if the broker or worker loop stalls.
"""

from __future__ import annotations

import os
import socket
import sys
from urllib.parse import urlparse

VALID_ROLES = ("worker", "beat")


def _encode_resp_command(*parts: str) -> bytes:
    """Encode a Redis command using the RESP2 array wire format."""
    chunks = [f"*{len(parts)}\r\n".encode("ascii")]
    for part in parts:
        raw = part.encode("utf-8")
        chunks.append(f"${len(raw)}\r\n".encode("ascii") + raw + b"\r\n")
    return b"".join(chunks)


def has_celery_process(role: str, proc_root: str = "/proc") -> bool:
    """Return True if a live OS process is running ``celery ... <role>``."""
    if role not in VALID_ROLES:
        raise ValueError(f"Unsupported Celery role: {role!r}")

    current_pid = os.getpid()
    role_bytes = role.encode("ascii")

    try:
        entries = os.listdir(proc_root)
    except OSError:
        return False

    for entry in entries:
        if not entry.isdigit() or int(entry) == current_pid:
            continue
        cmdline_path = os.path.join(proc_root, entry, "cmdline")
        try:
            with open(cmdline_path, "rb") as handle:
                raw = handle.read()
        except OSError:
            continue

        tokens = [tok for tok in raw.split(b"\x00") if tok]
        if not tokens:
            continue
        has_celery_bin = any(os.path.basename(tok) == b"celery" for tok in tokens)
        if has_celery_bin and role_bytes in tokens:
            return True

    return False


def check_redis_broker(broker_url: str, timeout: float = 2.0) -> bool:
    """Verify TCP + RESP PING health against the configured Redis broker."""
    parsed = urlparse(broker_url or "redis://redis:6379/0")
    host = parsed.hostname or "redis"
    port = parsed.port or 6379

    sock = None
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)

        if parsed.password:
            auth_cmd = (
                _encode_resp_command("AUTH", parsed.username, parsed.password)
                if parsed.username
                else _encode_resp_command("AUTH", parsed.password)
            )
            sock.sendall(auth_cmd)
            auth_reply = sock.recv(128)
            if not auth_reply.startswith(b"+OK"):
                return False

        sock.sendall(_encode_resp_command("PING"))
        reply = sock.recv(64)
        return b"PONG" in reply
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    """Run process and Redis broker checks for the requested Celery role."""
    args = sys.argv[1:] if argv is None else argv
    role = args[0] if args else "worker"
    if role not in VALID_ROLES:
        print(f"Invalid role '{role}'. Expected one of: {', '.join(VALID_ROLES)}", file=sys.stderr)
        return 1

    if not has_celery_process(role):
        print(f"Celery {role} process not found", file=sys.stderr)
        return 1

    broker_url = (
        os.environ.get("CELERY_BROKER_URL")
        or os.environ.get("REDIS_URL")
        or "redis://redis:6379/0"
    )
    if not check_redis_broker(broker_url):
        print(f"Redis broker unreachable at {broker_url}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
