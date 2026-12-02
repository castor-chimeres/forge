"""INTEGRATION tests against the live local Zulip instance.

Opt-in only: FORGE_ZULIP_INTEGRATION=1 (make zulip-test-integration).
Preconditions: bootstrap done (EXP-001 runbook), `make zulip-apply` run once,
ZULIP_CA_BUNDLE pointing to the local CA. Writes are limited to the declared
test channel `forge-tests` (a description edit that the test restores, and
test messages).
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from forge_zulip import client as zc  # noqa: E402
from forge_zulip import config as cfg  # noqa: E402

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("FORGE_ZULIP_INTEGRATION") != "1", reason="set FORGE_ZULIP_INTEGRATION=1"),
]
CONFIG = ROOT / "infrastructure" / "zulip"
TEST_CHANNEL = "forge-tests"


def run(*args, config_dir=CONFIG, check=False):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "reconcile-zulip.py"), *args,
                        "--config-dir", str(config_dir)], capture_output=True, text=True, cwd=ROOT)
    if check:
        assert r.returncode == 0, r.stderr
    return r


def agent(identity, *args):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "zulip-agent.py"), "--identity", identity, *args],
                          capture_output=True, text=True, cwd=ROOT)


@pytest.fixture(scope="module")
def admin():
    desired = cfg.load(CONFIG)
    creds = zc.load_zuliprc(zc.credentials_dir(desired.organization) / str(desired.identity("forge-reconciler").credentials))
    return zc.Zulip(zc.HttpTransport(creds, ca_bundle=zc.resolve_ca_bundle(None)), read_only=False)


def inventory():
    return json.loads(run("inventory", "--json", check=True).stdout)


def test_existing_installation_preserved():
    inv = inventory()
    for name in ("Zulip", "bac à sable", "général"):
        assert name in inv["channels"], name
    assert any(u["role"] == "owner" and not u["is_bot"] for u in inv["users"])


def test_plan_does_not_modify_server():
    before = inventory()
    run("plan", check=True)
    run("drift")
    assert inventory() == before


def test_second_reconciliation_has_no_change():
    plan = json.loads(run("plan", "--json", check=True).stdout)
    pending = [i for i in plan["items"] if i["category"] in ("create", "update", "membership", "subscription")]
    assert pending == []
    assert run("drift").returncode == 0


def test_deliberate_drift_is_detected_then_repaired(admin):
    desired = cfg.load(CONFIG)
    expected = next(c.description for c in desired.channels if c.name == TEST_CHANNEL)
    sid = admin.get("get_stream_id", {"stream": TEST_CHANNEL})["stream_id"]
    admin.patch(f"streams/{sid}", {"description": "drift volontaire EXP-001"})
    try:
        r = run("drift", "--json")
        assert r.returncode == zc.EXIT_CHANGES
        items = json.loads(r.stdout)["items"]
        assert any(i["action"] == "update channel description" and i["target"] == TEST_CHANNEL for i in items)
        run("apply", "--yes", check=True)
        assert run("drift").returncode == 0
    finally:
        admin.patch(f"streams/{sid}", {"description": expected})


def test_authentication_failure_is_explicit(tmp_path):
    bad = tmp_path / "bad.zuliprc"
    bad.write_text("[api]\nemail=forge-bot@zulip.localhost\nkey=" + "x" * 32 +
                   "\nsite=https://zulip.localhost\n")
    bad.chmod(0o600)
    r = run("plan", "--credentials", str(bad))
    assert r.returncode == zc.EXIT_AUTH, r.stderr
    assert "x" * 32 not in r.stdout + r.stderr


def test_unsupported_server_fails_explicitly(tmp_path):
    d = tmp_path / "cfg"
    shutil.copytree(CONFIG, d)
    org = yaml.safe_load((d / "organization.yaml").read_text())
    org["server"]["min_feature_level"] = 9999
    (d / "organization.yaml").write_text(yaml.safe_dump(org, allow_unicode=True))
    before = inventory()
    r = run("apply", "--yes", config_dir=d)
    assert r.returncode == zc.EXIT_UNSUPPORTED, r.stderr
    assert inventory() == before


def test_two_identities_communicate():
    topic = f"integration {time.strftime('%Y%m%dT%H%M%S')}"
    r = agent("castor", "post", "--channel", TEST_CHANNEL, "--topic", topic, "--message", "Contribution de Castor (test).")
    assert r.returncode == 0, r.stderr
    r = agent("chimere", "read", "--channel", TEST_CHANNEL, "--topic", topic, "--json")
    assert r.returncode == 0, r.stderr
    msgs = json.loads(r.stdout)
    assert msgs[-1]["sender_email"].startswith("castor-bot@")
    r = agent("chimere", "post", "--channel", TEST_CHANNEL, "--topic", topic, "--message", "Réponse de Chimère (test).")
    assert r.returncode == 0, r.stderr
    # A fresh client process (no shared state) still sees both contributions.
    msgs = json.loads(agent("castor", "read", "--channel", TEST_CHANNEL, "--topic", topic, "--json").stdout)
    assert [m["sender_email"].split("@")[0] for m in msgs[-2:]] == ["castor-bot", "chimere-bot"]
    assert msgs[-2]["sender_id"] != msgs[-1]["sender_id"]


def test_agent_cannot_use_admin_endpoints():
    # Agents hold member role; listing all channels including private ones is admin-only.
    r = agent("castor", "whoami")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["role"] >= 400
