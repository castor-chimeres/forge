"""SIMULATED tests: reconciler against the in-memory FakeZulip (no network)."""
import pytest

from forge_zulip import client as zc
from forge_zulip import reconcile as rc

MANAGED = ["atelier", "forge", "guildops-mmo", "daily", "signaux", "forge-tests"]


def ro(fake):
    return zc.Zulip(fake, read_only=True)


def rw(fake):
    return zc.Zulip(fake, read_only=False)


def test_plan_performs_no_write(desired, fake):
    before = fake.snapshot()
    plan = rc.build_plan(desired, rc.observe(ro(fake), desired))
    assert fake.writes() == []
    assert fake.snapshot() == before
    assert {i.target for i in plan.of("create") if i.action == "create channel"} == set(MANAGED)


def test_read_only_client_refuses_writes_before_network(fake):
    api = ro(fake)
    with pytest.raises(zc.WriteForbidden):
        api.post("channels/create", {"name": "x"})
    assert fake.calls == []


def test_apply_creates_missing_channels_and_groups(desired, fake):
    rc.apply(rw(fake), desired)
    for name in MANAGED:
        s = fake.stream(name)
        assert s["invite_only"] is False and s["is_web_public"] is False
        assert s["can_send_message_group"] == fake.gid["role:members"]
    assert set(fake.subs[fake.stream("forge")["stream_id"]]) == {8, 21, 22}
    assert 20 not in fake.subs[fake.stream("forge")["stream_id"]]  # reconciler reads no conversation
    assert sorted(fake.group("forge-agents")["members"]) == [21, 22]


def test_second_reconciliation_is_a_no_op(desired, fake):
    rc.apply(rw(fake), desired)
    n = len(fake.writes())
    plan = rc.build_plan(desired, rc.observe(ro(fake), desired))
    assert plan.changes == [] and plan.of("permission") == [] and plan.of("drift") == []
    rc.apply(rw(fake), desired)
    assert len(fake.writes()) == n


def test_existing_installation_preserved(desired, fake):
    default = {n: dict(fake.stream(n)) for n in ("Zulip", "bac à sable", "général")}
    rc.apply(rw(fake), desired)
    for n, s in default.items():
        assert fake.stream(n) == s
    assert all(m != "DELETE" for m, _ in fake.writes())
    assert not any(p.startswith("streams/") for m, p in fake.writes() if m == "PATCH")


def test_adopts_preexisting_channel_without_touching_permissions(desired, fake):
    sid = fake.add_stream("forge", "old description", subscribers=[8],
                          permissions={"can_send_message_group": fake.gid["role:everyone"],
                                       "can_administer_channel_group": fake.gid["role:administrators"],
                                       "can_add_subscribers_group": fake.gid["role:members"],
                                       "can_remove_subscribers_group": fake.gid["role:administrators"]})
    plan = rc.build_plan(desired, rc.observe(ro(fake), desired))
    assert any(i.action == "adopt channel" and i.target == "forge" for i in plan.items)
    assert not any(i.action == "create channel" and i.target == "forge" for i in plan.items)
    perm = [i for i in plan.of("permission") if i.target == "forge.can_send_message_group"]
    assert perm and "role:everyone -> role:members" in perm[0].detail
    rc.apply(rw(fake), desired)
    s = fake.streams[sid]
    assert s["description"] == "Construction de la Forge."           # non-permission update applied
    assert s["can_send_message_group"] == fake.gid["role:everyone"]  # permission NOT changed silently
    assert {21, 22} <= fake.subs[sid]


def test_permission_change_only_with_explicit_flag(desired, fake):
    sid = fake.add_stream("forge", "Construction de la Forge.", subscribers=[8, 21, 22],
                          permissions={"can_send_message_group": fake.gid["role:everyone"],
                                       "can_administer_channel_group": fake.gid["role:administrators"],
                                       "can_add_subscribers_group": fake.gid["role:members"],
                                       "can_remove_subscribers_group": fake.gid["role:administrators"]})
    rc.apply(rw(fake), desired, allow_permission_changes=True)
    assert fake.streams[sid]["can_send_message_group"] == fake.gid["role:members"]


def test_drift_detected_on_test_resource(desired, fake):
    rc.apply(rw(fake), desired)
    s = fake.stream("signaux")
    s["description"] = "edited by hand"
    s["can_send_message_group"] = fake.gid["role:everyone"]
    fake.subs[s["stream_id"]].discard(21)
    fake.group("forge-agents")["members"].append(8)
    plan = rc.build_plan(desired, rc.observe(ro(fake), desired))
    assert plan.has_drift
    actions = {(i.category, i.action, i.target) for i in plan.items}
    assert ("update", "update channel description", "signaux") in actions
    assert ("permission", "channel permission", "signaux.can_send_message_group") in actions
    assert ("subscription", "subscribe", "castor -> signaux") in actions
    assert ("drift", "undeclared group members", "forge-agents") in actions


def test_no_automatic_deletion_or_removal(desired, fake):
    rc.apply(rw(fake), desired)
    fake.add_stream("hors-declaration", "x", subscribers=[21])
    fake.group("forge-agents")["members"].append(8)
    rc.apply(rw(fake), desired)
    assert any(s["name"] == "hors-declaration" for s in fake.streams.values())
    assert 21 in fake.subs[fake.stream("hors-declaration")["stream_id"]]
    assert 8 in fake.group("forge-agents")["members"]
    plan = rc.build_plan(desired, rc.observe(ro(fake), desired))
    assert ("drift", "undeclared subscription", "castor -> hors-declaration") in {
        (i.category, i.action, i.target) for i in plan.items}


def test_authentication_failure_is_explicit(desired, fake):
    fake.auth_ok = False
    with pytest.raises(zc.AuthFailed) as e:
        rc.observe(ro(fake), desired)
    assert e.value.exit_code == zc.EXIT_AUTH


def test_unsupported_feature_level_fails_explicitly(desired):
    from fake_zulip import FakeZulip

    old = FakeZulip(feature_level=400)
    with pytest.raises(zc.Unsupported) as e:
        rc.observe(ro(old), desired)
    assert e.value.exit_code == zc.EXIT_UNSUPPORTED
    assert old.writes() == []


def test_missing_bots_are_blocked_and_apply_refuses(desired):
    from fake_zulip import FakeZulip

    fake = FakeZulip(with_bots=False, me_email="owner@example.org")
    plan = rc.build_plan(desired, rc.observe(ro(fake), desired))
    blocked = {i.target for i in plan.of("blocked")}
    assert blocked == {"forge-reconciler", "castor", "chimere"}
    with pytest.raises(zc.PreconditionFailed):
        rc.apply(rw(fake), desired)
    assert fake.writes() == []


def test_apply_requires_administrator(desired, fake):
    with pytest.raises(zc.PreconditionFailed, match="not an organization administrator"):
        rc.apply(rw(fake.as_identity(21)), desired)
    assert fake.writes() == []


def test_role_drift_is_reported_never_changed(desired, fake):
    fake.users[21]["role"] = 200
    plan = rc.build_plan(desired, rc.observe(ro(fake), desired))
    assert any(i.category == "drift" and i.action == "role" and i.target == "castor" for i in plan.items)
    rc.apply(rw(fake), desired)
    assert fake.users[21]["role"] == 200
    assert not any(p.startswith("users/") for _, p in fake.writes())


def test_inventory_masks_human_emails(desired, fake):
    inv = rc.inventory(rc.observe(ro(fake), desired))
    owner = next(u for u in inv["users"] if u["user_id"] == 8)
    assert owner["email"] == "ow***@example.org"
