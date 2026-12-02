"""SIMULATED: two distinct agent identities collaborate through zulip-agent.py."""
import importlib.util
import json

import pytest

from conftest import ROOT
from forge_zulip import client as zc
from forge_zulip import reconcile as rc

spec = importlib.util.spec_from_file_location("zulip_agent", ROOT / "scripts" / "zulip-agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


@pytest.fixture
def ready(desired, fake):
    rc.apply(zc.Zulip(fake, read_only=False), desired)
    return fake


def test_two_identities_converse(ready, capsys):
    fake = ready
    human = fake.as_identity(8)
    zc.Zulip(human, read_only=False).post("messages", {"type": "stream", "to": "forge", "topic": "EXP-001",
                                                       "content": "Intention : documenter le runbook."})
    assert agent.main(["--identity", "castor", "read", "--channel", "forge", "--topic", "EXP-001", "--json"],
                      transport=fake.as_identity(21)) == 0
    seen = json.loads(capsys.readouterr().out)
    assert seen[-1]["sender_id"] == 8
    assert agent.main(["--identity", "castor", "post", "--channel", "forge", "--topic", "EXP-001",
                       "--message", "Proposition de plan."], transport=fake.as_identity(21)) == 0
    capsys.readouterr()
    assert agent.main(["--identity", "chimere", "read", "--channel", "forge", "--topic", "EXP-001", "--json"],
                      transport=fake.as_identity(22)) == 0
    seen = json.loads(capsys.readouterr().out)
    assert [m["sender_id"] for m in seen] == [8, 21]
    assert agent.main(["--identity", "chimere", "post", "--channel", "forge", "--topic", "EXP-001",
                       "--message", "Relu, une question."], transport=fake.as_identity(22)) == 0
    senders = [m["sender_id"] for m in fake.messages]
    assert senders == [8, 21, 22]


def test_agent_refuses_admin_credentials(ready, capsys):
    ready.users[21]["role"] = 200
    rc_ = agent.main(["--identity", "castor", "whoami"], transport=ready.as_identity(21))
    assert rc_ == zc.EXIT_PRECONDITION
    assert "administrative role" in capsys.readouterr().err


def test_agent_refuses_credentials_of_another_identity(ready, capsys):
    assert agent.main(["--identity", "castor", "whoami"], transport=ready.as_identity(22)) == zc.EXIT_PRECONDITION


def test_automation_identity_is_not_an_agent(ready, capsys):
    assert agent.main(["--identity", "forge-reconciler", "whoami"], transport=ready.as_identity(20)) == zc.EXIT_PRECONDITION


def test_agent_limited_to_declared_channels(ready, capsys):
    assert agent.main(["--identity", "castor", "post", "--channel", "guildops-mmo", "--topic", "t",
                       "--message", "x"], transport=ready.as_identity(21)) == zc.EXIT_PRECONDITION
    assert not any(m["sender_id"] == 21 for m in ready.messages)
