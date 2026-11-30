"""Minimal Zulip REST client for the Forge (EXP-001).

Design constraints:
- Official REST API only (paths verified against the OpenAPI spec of the
  installed server, Zulip 13.3 / feature level 517).
- TLS is always verified. There is deliberately no "insecure" option; a local
  CA bundle can be supplied instead.
- Secrets (API keys) never appear in exceptions, reprs or logs.
- A client opened in read-only mode refuses every non-GET request before any
  network I/O: this is what guarantees that `plan`, `drift` and `inventory`
  perform no write on the server.
"""
from __future__ import annotations

import configparser
import json
import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CHANGES = 2
EXIT_PRECONDITION = 3
EXIT_UNSUPPORTED = 4
EXIT_AUTH = 5


class ForgeZulipError(Exception):
    exit_code = EXIT_ERROR


class PreconditionFailed(ForgeZulipError):
    exit_code = EXIT_PRECONDITION


class Unsupported(ForgeZulipError):
    exit_code = EXIT_UNSUPPORTED


class AuthFailed(ForgeZulipError):
    exit_code = EXIT_AUTH


class WriteForbidden(ForgeZulipError):
    """A write was attempted through a read-only client (programming error)."""


class ApiError(ForgeZulipError):
    def __init__(self, method: str, path: str, status: int, code: str | None, msg: str):
        super().__init__(f"{method} /api/v1/{path} failed: HTTP {status} {code or ''} {msg}".strip())
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Credentials:
    email: str
    key: str = field(repr=False)
    site: str
    cert_bundle: str | None = None
    source: str = ""

    def __str__(self) -> str:  # never leak the key
        return f"Credentials(email={self.email!r}, site={self.site!r}, source={self.source!r})"


def load_zuliprc(path: str | os.PathLike[str]) -> Credentials:
    """Load a zuliprc file, refusing files readable by group/others."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise PreconditionFailed(f"credentials file not found: {p} (see EXP-001 runbook, 'Bootstrap')")
    mode = stat.S_IMODE(p.stat().st_mode)
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PreconditionFailed(f"credentials file {p} has mode {oct(mode)}; run: chmod 600 {p}")
    cp = configparser.ConfigParser()
    cp.read(p, encoding="utf-8")
    if not cp.has_section("api"):
        raise PreconditionFailed(f"credentials file {p} has no [api] section")
    api = cp["api"]
    missing = [k for k in ("email", "key", "site") if not api.get(k)]
    if missing:
        raise PreconditionFailed(f"credentials file {p} misses: {', '.join(missing)}")
    return Credentials(
        email=api["email"].strip(),
        key=api["key"].strip(),
        site=api["site"].strip().rstrip("/"),
        cert_bundle=api.get("cert_bundle") or None,
        source=str(p),
    )


Transport = Callable[[str, str, dict[str, Any] | None], tuple[int, dict[str, Any]]]


def _encode(params: dict[str, Any] | None) -> dict[str, str] | None:
    """Zulip expects JSON-encoded values for lists, objects and booleans."""
    if params is None:
        return None
    out: dict[str, str] = {}
    for k, v in params.items():
        out[k] = v if isinstance(v, str) else json.dumps(v)
    return out


class HttpTransport:
    """requests-based transport with mandatory TLS verification."""

    # Zulip rate-limits per user (HTTP 429 RATE_LIMIT_HIT, request NOT executed, so a
    # retry is safe even for writes). Bounded: at most MAX_RATE_LIMIT_RETRIES waits
    # and MAX_RATE_LIMIT_WAIT seconds in total, then the 429 is reported as is.
    MAX_RATE_LIMIT_RETRIES = 5
    MAX_RATE_LIMIT_WAIT = 90.0

    def __init__(self, creds: Credentials, ca_bundle: str | None = None, timeout: float = 15.0,
                 sleep: Callable[[float], None] = time.sleep):
        import requests  # local import keeps unit tests free of network deps

        self._requests = requests
        self.site = creds.site
        self.session = requests.Session()
        self.session.auth = (creds.email, creds.key)
        self.session.headers["User-Agent"] = "forge-zulip-reconciler/0.1"
        bundle = ca_bundle or creds.cert_bundle
        if bundle:
            b = Path(bundle).expanduser()
            if not b.is_file():
                raise PreconditionFailed(f"CA bundle not found: {b}")
            self.verify: str | bool = str(b)
        else:
            self.verify = True  # system trust store; never False
        self.session.verify = self.verify
        self.timeout = timeout
        self._sleep = sleep
        self.rate_limit_waits = 0

    def __call__(self, method: str, path: str, params: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        waited = 0.0
        for attempt in range(self.MAX_RATE_LIMIT_RETRIES + 1):
            status, data, retry_after = self._send(method, path, params)
            if status != 429 or attempt == self.MAX_RATE_LIMIT_RETRIES:
                return status, data
            delay = min(max(retry_after, 0.0) + 0.5, 60.0)
            if waited + delay > self.MAX_RATE_LIMIT_WAIT:
                return status, data
            self._sleep(delay)
            waited += delay
            self.rate_limit_waits += 1
        return status, data  # pragma: no cover

    def _send(self, method: str, path: str, params: dict[str, Any] | None) -> tuple[int, dict[str, Any], float]:
        url = f"{self.site}/api/v1/{path}"
        enc = _encode(params)
        req = self._requests
        try:
            if method == "GET":
                r = self.session.get(url, params=enc, timeout=self.timeout)
            else:
                r = self.session.request(method, url, data=enc, timeout=self.timeout)
        except req.exceptions.SSLError as e:
            reason = str(e).split("(Caused by")[-1][:200]
            raise PreconditionFailed(
                f"TLS verification failed for {self.site} ({reason.strip()}). "
                "Provide the local CA with --ca-bundle or ZULIP_CA_BUNDLE; verification is never disabled."
            ) from None
        except req.exceptions.ConnectionError:
            raise PreconditionFailed(f"cannot connect to {self.site}") from None
        except req.exceptions.Timeout:
            raise PreconditionFailed(f"timeout contacting {self.site}") from None
        try:
            data = r.json()
        except ValueError:
            data = {"result": "error", "msg": f"non-JSON response ({r.headers.get('content-type')})"}
        retry_after = 0.0
        if r.status_code == 429:
            try:
                retry_after = float(data.get("retry-after") or r.headers.get("Retry-After") or 1.0)
            except (TypeError, ValueError):
                retry_after = 1.0
        return r.status_code, data, retry_after


# The only non-GET calls a read-only client may make, and only when explicitly
# enabled: Zulip exposes realm settings solely through POST /register, which
# allocates a transient in-memory event queue; we delete it right away.
EPHEMERAL_QUEUE_CALLS = {("POST", "register"), ("DELETE", "events")}


class Zulip:
    """Thin API wrapper. `read_only=True` forbids every non-GET call, except the
    transient event-queue pair when `allow_ephemeral_queue=True`."""

    def __init__(self, transport: Transport, *, read_only: bool, allow_ephemeral_queue: bool = False):
        self._t = transport
        self.read_only = read_only
        self.allow_ephemeral_queue = allow_ephemeral_queue
        self.writes: list[tuple[str, str]] = []  # audit trail (method, path), no payloads
        self.ephemeral: list[tuple[str, str]] = []

    def call(self, method: str, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        method = method.upper()
        if method != "GET":
            if self.read_only and self.allow_ephemeral_queue and (method, path) in EPHEMERAL_QUEUE_CALLS:
                self.ephemeral.append((method, path))
            elif self.read_only:
                raise WriteForbidden(f"refusing {method} /api/v1/{path}: client is read-only")
            else:
                self.writes.append((method, path))
        status, data = self._t(method, path, params)
        if status == 401 or data.get("code") in ("UNAUTHORIZED", "INVALID_API_KEY", "USER_DEACTIVATED", "REALM_DEACTIVATED"):
            raise AuthFailed(f"authentication failed ({data.get('code') or status}): check the zuliprc credentials")
        if data.get("result") != "success":
            raise ApiError(method, path, status, data.get("code"), str(data.get("msg", ""))[:300])
        return data

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("GET", path, params)

    def post(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("POST", path, params)

    def patch(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("PATCH", path, params)

    def delete(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("DELETE", path, params)


def resolve_ca_bundle(cli_value: str | None) -> str | None:
    return cli_value or os.environ.get("ZULIP_CA_BUNDLE") or None


def credentials_dir(org: dict[str, Any]) -> Path:
    c = org.get("credentials", {})
    env = c.get("directory_env", "FORGE_ZULIP_CREDENTIALS_DIR")
    return Path(os.environ.get(env) or c.get("default_directory", "~/.config/castor-forge/zulip")).expanduser()
