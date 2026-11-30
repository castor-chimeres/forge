"""SIMULATED / static tests: configuration validation, credentials, TLS, secrets in Git."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from conftest import CONFIG_DIR, ROOT
from forge_zulip import client as zc
from forge_zulip import config as cfg


def test_declared_configuration_is_valid(desired):
    names = [c.name for c in desired.channels]
    assert names[:5] == ["atelier", "forge", "guildops-mmo", "daily", "signaux"]
    assert set(names[5:]) == {"forge-tests", "forge-tests-prive"}
    assert all(not c.access["is_web_public"] for c in desired.channels)
    assert [c.name for c in desired.channels if c.access["invite_only"]] == ["forge-tests-prive"]
    agents = [i for i in desired.identities if i.kind == "agent"]
    assert {a.id for a in agents} == {"castor", "chimere"}
    assert len({a.credentials for a in agents}) == 2  # distinct credentials per identity


def _mutated(tmp_path, file, mutate):
    d = tmp_path / "cfg"
    shutil.copytree(CONFIG_DIR, d)
    data = yaml.safe_load((d / file).read_text(encoding="utf-8"))
    mutate(data)
    (d / file).write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return d


def test_agent_with_admin_role_is_rejected(tmp_path):
    def m(d):
        next(i for i in d["identities"] if i["id"] == "castor")["expected_role"] = "administrator"
    with pytest.raises(cfg.ConfigError, match="administrative role"):
        cfg.load(_mutated(tmp_path, "identities.yaml", m))


def test_web_public_channel_is_rejected(tmp_path):
    def m(d):
        d["channels"][0]["is_web_public"] = True
    with pytest.raises(cfg.ConfigError, match="web-public"):
        cfg.load(_mutated(tmp_path, "channels.yaml", m))


def test_unknown_group_reference_is_rejected(tmp_path):
    def m(d):
        d["groups"][0]["members"].append("ghost")
    with pytest.raises(cfg.ConfigError, match="unknown identity"):
        cfg.load(_mutated(tmp_path, "groups.yaml", m))


def test_zuliprc_with_loose_permissions_is_refused(tmp_path):
    rc = tmp_path / "x.zuliprc"
    rc.write_text("[api]\nemail=a-bot@zulip.localhost\nkey=SECRETKEY123\nsite=https://zulip.localhost\n")
    os.chmod(rc, 0o644)
    with pytest.raises(zc.PreconditionFailed, match="chmod 600"):
        zc.load_zuliprc(rc)
    os.chmod(rc, 0o600)
    creds = zc.load_zuliprc(rc)
    assert "SECRETKEY123" not in repr(creds) and "SECRETKEY123" not in str(creds)


def test_tls_verification_is_never_disabled(tmp_path):
    creds = zc.Credentials("a@b", "k", "https://zulip.localhost")
    assert zc.HttpTransport(creds).session.verify is True
    ca = tmp_path / "ca.crt"
    ca.write_text("dummy")
    assert zc.HttpTransport(creds, ca_bundle=str(ca)).session.verify == str(ca)
    with pytest.raises(zc.PreconditionFailed):
        zc.HttpTransport(creds, ca_bundle=str(tmp_path / "missing.crt"))
    src = (ROOT / "scripts" / "forge_zulip" / "client.py").read_text()
    assert "verify=False" not in src and "verify = False" not in src


SECRET_PATTERNS = [
    re.compile(r"^\s*key\s*=\s*[A-Za-z0-9]{20,}\s*$", re.M),      # zuliprc api key
    re.compile(r"ZULIP__[A-Z_]+=[0-9a-f]{32,}"),                   # docker-zulip .env secrets
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def test_no_credentials_in_git_tracked_or_staged_files():
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                           cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    offenders = []
    for f in files:
        p = ROOT / f
        if f.endswith((".zuliprc", ".env", ".key")) or Path(f).name in ("zuliprc", ".env"):
            offenders.append(f)
            continue
        if not p.is_file() or p.stat().st_size > 1_000_000:
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        if any(pat.search(text) for pat in SECRET_PATTERNS) and "tests/zulip/" not in f:
            offenders.append(f)
    assert offenders == []


def test_gitignore_excludes_credentials():
    gi = (ROOT / ".gitignore").read_text()
    for pat in ("*.zuliprc", "zuliprc", ".env", "*.key"):
        assert pat in gi


# ------------------------------------------------------------- rate limiting (HTTP 429)

class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.headers = status, body, {}

    def json(self):
        return self._body


def _transport(responses, sleeps):
    import forge_zulip.client as zc
    t = zc.HttpTransport.__new__(zc.HttpTransport)
    t.site, t.timeout, t._sleep, t.rate_limit_waits = "https://zulip.localhost", 1, sleeps.append, 0
    t._requests = __import__("requests")
    seq = iter(responses)

    class S:
        def get(self, *a, **k):
            return next(seq)
        request = get
    t.session = S()
    return t


def test_rate_limit_is_retried_with_retry_after_and_bounded():
    limited = _Resp(429, {"result": "error", "code": "RATE_LIMIT_HIT", "retry-after": 2.0})
    sleeps: list[float] = []
    t = _transport([limited, limited, _Resp(200, {"result": "success"})], sleeps)
    assert t("GET", "users", None) == (200, {"result": "success"})
    assert sleeps == [2.5, 2.5]

    sleeps = []
    t = _transport([limited] * 20, sleeps)
    status, body = t("POST", "messages", {"x": 1})
    assert status == 429 and body["code"] == "RATE_LIMIT_HIT"  # reported, not swallowed
    assert len(sleeps) <= t.MAX_RATE_LIMIT_RETRIES and sum(sleeps) <= t.MAX_RATE_LIMIT_WAIT
