"""INTEGRATION — server-side restrictions, probed DIRECTLY through the Zulip REST API.

Independent of scripts/forge_zulip and scripts/zulip-agent.py: raw `requests`
calls with each identity's own zuliprc. What is tested here is what the Zulip
SERVER enforces, i.e. what still holds if an agent bypasses our client tools.

Opt-in: FORGE_ZULIP_INTEGRATION=1 and ZULIP_CA_BUNDLE (strict TLS).
Preconditions: identities bootstrapped, `make zulip-apply` and
`make zulip-apply ZULIP_ARGS=--allow-permission-changes` done, owner-only realm
settings set by the owner (EXP-001 runbook).

Probe design: every probe is harmless if the server wrongly accepts it —
permission updates use new == old (no-op), created names are dedicated probe
names (reported if they ever appear), and the only state change performed on
purpose (self-subscription to a public channel) is reverted immediately.
"""
from __future__ import annotations

import configparser
import os
import time
from pathlib import Path

import pytest
import requests
import yaml

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("FORGE_ZULIP_INTEGRATION") != "1", reason="set FORGE_ZULIP_INTEGRATION=1"),
]

CRED_DIR = Path(os.environ.get("FORGE_ZULIP_CREDENTIALS_DIR", "~/.config/castor-forge/zulip")).expanduser()
SITE = "https://zulip.localhost"
IDENTITIES = Path(__file__).resolve().parents[3] / "infrastructure" / "zulip" / "identities.yaml"
PROBE = f"exp001-probe-{time.strftime('%Y%m%d%H%M%S')}"


class Raw:
    """Bare HTTP session for one identity. Strict TLS, no forge_zulip code."""

    def __init__(self, identity: str):
        # Plain YAML read (not forge_zulip) to find the identity's credentials file.
        decl = {i["id"]: i for i in yaml.safe_load(IDENTITIES.read_text())["identities"]}
        cp = configparser.ConfigParser()
        assert cp.read(CRED_DIR / decl[identity]["credentials"]), f"missing credentials for {identity}"
        self.email = cp["api"]["email"]
        self.s = requests.Session()
        self.s.auth = (cp["api"]["email"], cp["api"]["key"])
        ca = os.environ.get("ZULIP_CA_BUNDLE")
        assert ca, "ZULIP_CA_BUNDLE is required (strict TLS)"
        self.s.verify = ca

    def req(self, method: str, path: str, **params):
        enc = {k: (v if isinstance(v, str) else __import__("json").dumps(v)) for k, v in params.items()}
        url = f"{SITE}/api/v1/{path}"
        for _ in range(6):  # bounded: honour Zulip's per-user rate limit (429 = request not executed)
            r = self.s.get(url, params=enc, timeout=15) if method == "GET" else self.s.request(method, url, data=enc, timeout=15)
            if r.status_code != 429:
                break
            time.sleep(min(float(r.json().get("retry-after") or 1.0) + 0.5, 60.0))
        return r.status_code, r.json()


def denied(resp) -> bool:
    """A permission refusal. A rate-limit 429 is NOT a refusal: it would let a negative test pass falsely."""
    status, body = resp
    assert status != 429 and body.get("code") != "RATE_LIMIT_HIT", "rate limited, inconclusive"
    return body.get("result") == "error" and 400 <= status < 500


def no_content(resp) -> bool:
    status, body = resp
    assert status != 429, "rate limited, inconclusive"
    return denied(resp) or (body.get("result") == "success" and body.get("messages") == [])


def ok(resp) -> bool:
    return resp[1].get("result") == "success"


@pytest.fixture(scope="module")
def castor():
    return Raw("castor")


@pytest.fixture(scope="module")
def reconciler():
    return Raw("forge-reconciler")


@pytest.fixture(scope="module")
def ids(reconciler):
    groups = {g["name"]: g for g in reconciler.req("GET", "user_groups")[1]["user_groups"]}
    streams = {s["name"]: s for s in reconciler.req("GET", "streams", include_all=True)[1]["streams"]}
    users = {u["email"].split("@")[0]: u for u in reconciler.req("GET", "users")[1]["members"]}
    return {"groups": groups, "streams": streams, "users": users}


# ------------------------------------------------------------- agents: forbidden actions

def test_agent_cannot_create_channel(castor, ids):
    assert denied(castor.req("POST", "channels/create", name=PROBE + "-a", subscribers=[]))
    assert denied(castor.req("POST", "users/me/subscriptions", subscriptions=[{"name": PROBE + "-b"}]))


def test_agent_cannot_create_bot(castor):
    # Server rule (require_human_non_guest_user) + realm can_create_bots_group.
    assert denied(castor.req("POST", "bots", full_name="Probe", short_name=PROBE))


def test_agent_cannot_change_realm_permissions(castor, ids):
    admins = ids["groups"]["role:administrators"]["id"]
    assert denied(castor.req("PATCH", "realm", can_create_bots_group={"new": admins, "old": admins}))


def test_agent_cannot_change_channel_permissions(castor, ids):
    s = ids["streams"]["forge-tests"]
    cur = s["can_send_message_group"]
    assert denied(castor.req("PATCH", f"streams/{s['stream_id']}", can_send_message_group={"new": cur, "old": cur}))
    assert denied(castor.req("PATCH", f"streams/{s['stream_id']}", is_private=False))


def test_agent_cannot_create_or_escalate_groups(castor, ids):
    me = ids["users"]["castor-bot"]["user_id"]
    humains = ids["groups"]["forge-humains"]
    agents = ids["groups"]["forge-agents"]
    assert denied(castor.req("POST", "user_groups/create", name=PROBE, description="probe", members=[me]))
    assert denied(castor.req("POST", f"user_groups/{humains['id']}/members", add=[me]))       # join the privileged group
    cur = agents["can_manage_group"]
    assert denied(castor.req("PATCH", f"user_groups/{agents['id']}", can_manage_group={"new": cur, "old": cur}))


def test_agent_cannot_add_subscribers_or_change_roles(castor, ids):
    chimere = ids["users"]["chimere-bot"]["user_id"]
    me = ids["users"]["castor-bot"]["user_id"]
    assert denied(castor.req("POST", "users/me/subscriptions", subscriptions=[{"name": "guildops-mmo"}],
                             principals=[chimere]))
    assert denied(castor.req("PATCH", f"users/{me}", role=200))


def test_probe_resources_were_not_created(reconciler):
    streams = {s["name"] for s in reconciler.req("GET", "streams", include_all=True)[1]["streams"]}
    groups = {g["name"] for g in reconciler.req("GET", "user_groups")[1]["user_groups"]}
    assert not {n for n in streams | groups if n.startswith(PROBE)}


# ------------------------------------------------------------- subscription vs access control

def test_public_channel_content_readable_without_subscription(castor, ids):
    """Observed reality: subscription is NOT access control for public channels."""
    sid = ids["streams"]["bac à sable"]["stream_id"]
    subs = {s["stream_id"] for s in castor.req("GET", "users/me/subscriptions")[1]["subscriptions"]}
    assert sid not in subs
    assert ok(castor.req("GET", "messages", anchor="newest", num_before=1, num_after=0,
                         narrow=[{"operator": "channel", "operand": sid}]))


def test_agent_can_self_subscribe_to_public_channel(castor, ids):
    """Also reality: an agent can join any public channel; we revert immediately."""
    r = castor.req("POST", "users/me/subscriptions", subscriptions=[{"name": "bac à sable"}])
    try:
        assert ok(r)
    finally:
        castor.req("DELETE", "users/me/subscriptions", subscriptions=["bac à sable"])
    subs = {s["name"] for s in castor.req("GET", "users/me/subscriptions")[1]["subscriptions"]}
    assert "bac à sable" not in subs


def test_private_channel_is_inaccessible_to_agents(castor, ids):
    s = ids["streams"]["forge-tests-prive"]
    visible = {x["stream_id"] for x in castor.req("GET", "streams")[1]["streams"]}
    assert s["stream_id"] not in visible
    # Observed on 13.3: a narrow on an inaccessible channel is not an error, it returns
    # success with NO message (existence is not revealed). Either outcome is a refusal of
    # content; conclusive only once the owner has posted in the channel (EXP-001 §8).
    assert no_content(castor.req("GET", "messages", anchor="newest", num_before=50, num_after=0,
                                 narrow=[{"operator": "channel", "operand": s["stream_id"]}]))
    assert denied(castor.req("POST", "users/me/subscriptions", subscriptions=[{"name": "forge-tests-prive"}]))
    assert denied(castor.req("GET", f"streams/{s['stream_id']}/members"))


# ------------------------------------------------------------- forge-reconciler: actual capabilities

def test_reconciler_is_administrator_not_owner(reconciler):
    me = reconciler.req("GET", "users/me")[1]
    assert me["is_bot"] and me["role"] == 200


def test_reconciler_cannot_create_bots(reconciler):
    assert denied(reconciler.req("POST", "bots", full_name="Probe", short_name=PROBE + "r"))


def test_reconciler_cannot_change_owner_only_settings(reconciler, ids):
    owners = ids["groups"]["role:owners"]["id"]
    status, body = reconciler.req("PATCH", "realm", can_manage_all_groups={"new": owners, "old": owners})
    assert body.get("result") == "error" and "owner" in body.get("msg", "").lower()


def test_reconciler_subscribes_to_no_channel(reconciler):
    assert reconciler.req("GET", "users/me/subscriptions")[1]["subscriptions"] == []


def test_reconciler_capability_inventory(reconciler, ids):
    """Documents (does not endorse) what the admin token can do: see EXP-001 §residual limits."""
    sid = ids["streams"]["forge"]["stream_id"]
    r = reconciler.req("GET", "messages", anchor="newest", num_before=50, num_after=0,
                       narrow=[{"operator": "channel", "operand": sid}])
    can_read_public = f"{len(r[1].get('messages', []))} message(s) returned" if ok(r) else "refused"
    sees_private_metadata = "forge-tests-prive" in ids["streams"]
    prive = ids["streams"]["forge-tests-prive"]["stream_id"]
    r = reconciler.req("GET", "messages", anchor="newest", num_before=50, num_after=0,
                       narrow=[{"operator": "channel", "operand": prive}])
    can_read_private = f"{len(r[1].get('messages', []))} message(s) returned" if ok(r) else "refused"
    print(f"\nreconciler: read public content={can_read_public}, private metadata={sees_private_metadata}, "
          f"private content={can_read_private}")
    assert sees_private_metadata
