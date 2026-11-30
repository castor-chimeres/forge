"""In-memory fake of the subset of the Zulip REST API used by the reconciler.

SIMULATED: models the documented behaviour of Zulip 13.3 / FL 517 for the
endpoints we call. It is not proof of real server behaviour; integration tests
(tests/zulip/integration) cover the live instance.
"""
from __future__ import annotations

import copy
import itertools
import re
from typing import Any

OWNER_ONLY_REALM = {"can_create_groups", "can_invite_users_group", "can_manage_all_groups"}
SYSTEM_GROUPS = ["role:nobody", "role:owners", "role:administrators", "role:moderators",
                 "role:fullmembers", "role:members", "role:everyone", "role:internet"]


class FakeZulip:
    def __init__(self, *, feature_level: int = 517, me_email: str = "forge-reconciler-bot@zulip.localhost",
                 with_bots: bool = True):
        self.feature_level = feature_level
        self.auth_ok = True
        self.calls: list[tuple[str, str, dict | None]] = []
        self._ids = itertools.count(100)
        self.groups: dict[int, dict[str, Any]] = {}
        for i, name in enumerate(SYSTEM_GROUPS, start=9):
            self.groups[i] = {"id": i, "name": name, "description": "", "members": [], "direct_subgroup_ids": [],
                              "is_system_group": True, "deactivated": False, "can_manage_group": 9}
        self.gid = {g["name"]: g["id"] for g in self.groups.values()}
        m, o = self.gid["role:members"], self.gid["role:owners"]
        # Values observed at discovery on the live instance (2026-11-30).
        self.realm = {"can_create_public_channel_group": m, "can_create_private_channel_group": m,
                      "can_create_web_public_channel_group": o, "can_create_bots_group": m,
                      "can_create_write_only_bots_group": m, "can_add_subscribers_group": m,
                      "can_create_groups": m, "can_invite_users_group": m, "can_manage_all_groups": o}
        self.queues: set[str] = set()
        self.users: dict[int, dict[str, Any]] = {
            8: {"user_id": 8, "full_name": "Owner", "email": "owner@example.org", "is_bot": False,
                "bot_type": None, "role": 100, "is_active": True},
        }
        if with_bots:
            self.add_bot(20, "forge-reconciler", "Forge Reconciler", role=200)
            self.add_bot(21, "castor", "Castor")
            self.add_bot(22, "chimere", "Chimère")
        self.me_id = next(u["user_id"] for u in self.users.values() if u["email"] == me_email)
        self.streams: dict[int, dict[str, Any]] = {}
        self.subs: dict[int, set[int]] = {}
        self.messages: list[dict[str, Any]] = []
        for name in ("Zulip", "bac à sable", "général"):
            self.add_stream(name, "default", subscribers=[8], permissions={
                "can_send_message_group": self.gid["role:everyone"],
                "can_administer_channel_group": self.gid["role:nobody"],
                "can_add_subscribers_group": self.gid["role:nobody"],
                "can_remove_subscribers_group": self.gid["role:administrators"],
            })

    # -- helpers
    def add_bot(self, uid: int, short: str, name: str, role: int = 400) -> None:
        self.users[uid] = {"user_id": uid, "full_name": name, "email": f"{short}-bot@zulip.localhost",
                           "is_bot": True, "bot_type": 1, "role": role, "is_active": True}

    def add_stream(self, name: str, description: str, *, subscribers=(), invite_only=False,
                   permissions: dict[str, Any] | None = None) -> int:
        sid = next(self._ids)
        g = self.gid
        # Server defaults for every channel group setting (Stream.stream_permission_group_settings, 13.3).
        defaults = {"can_add_subscribers_group": g["role:nobody"],
                    "can_administer_channel_group": {"direct_members": [self.me_id], "direct_subgroups": []},
                    "can_remove_subscribers_group": g["role:administrators"],
                    "can_send_message_group": g["role:everyone"], "can_subscribe_group": g["role:nobody"],
                    "can_move_messages_within_channel_group": g["role:nobody"],
                    "can_resolve_topics_group": g["role:nobody"], "can_delete_any_message_group": g["role:nobody"]}
        self.streams[sid] = {"stream_id": sid, "name": name, "description": description, "invite_only": invite_only,
                             "is_web_public": False, "history_public_to_subscribers": True, "is_archived": False,
                             **defaults, **(permissions or {})}
        self.subs[sid] = set(subscribers)
        return sid

    def stream(self, name: str) -> dict[str, Any]:
        return next(s for s in self.streams.values() if s["name"] == name)

    def group(self, name: str) -> dict[str, Any]:
        return next(g for g in self.groups.values() if g["name"] == name)

    def snapshot(self) -> Any:
        return copy.deepcopy((self.users, self.groups, self.streams, self.subs, self.messages))

    EPHEMERAL = {("POST", "register"), ("DELETE", "events")}

    def writes(self) -> list[tuple[str, str]]:
        """Persistent writes (the transient event-queue pair is excluded, see ephemeral())."""
        return [(m, p) for m, p, _ in self.calls if m != "GET" and (m, p) not in self.EPHEMERAL]

    def ephemeral(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p, _ in self.calls if (m, p) in self.EPHEMERAL]

    def realm_names(self, k: str) -> list[str]:
        v = self.realm[k]
        if isinstance(v, int):
            return [self.groups[v]["name"]]
        return sorted(self.groups[g]["name"] for g in v["direct_subgroups"])

    def as_identity(self, uid: int) -> "FakeZulip":
        clone = copy.copy(self)
        clone.me_id = uid
        return clone

    # -- transport
    def __call__(self, method: str, path: str, params: dict | None) -> tuple[int, dict[str, Any]]:
        self.calls.append((method, path, copy.deepcopy(params)))
        if not self.auth_ok and path != "server_settings":
            return 401, {"result": "error", "code": "UNAUTHORIZED", "msg": "Invalid API key"}
        p = params or {}
        ok = lambda **kw: (200, {"result": "success", "msg": "", **kw})  # noqa: E731
        if method == "GET":
            if path == "server_settings":
                return ok(zulip_version="13.3", zulip_feature_level=self.feature_level,
                          realm_url="https://zulip.localhost", realm_name="Castor & Chimères")
            if path == "users/me":
                return ok(**self.users[self.me_id])
            if path == "users":
                return ok(members=list(copy.deepcopy(self.users).values()))
            if path == "user_groups":
                return ok(user_groups=copy.deepcopy(list(self.groups.values())))
            if path == "streams":
                return ok(streams=copy.deepcopy(list(self.streams.values())))
            if m := re.fullmatch(r"streams/(\d+)/members", path):
                return ok(subscribers=sorted(self.subs[int(m[1])]))
            if path == "messages":
                ch = next(n["operand"] for n in p["narrow"] if n["operator"] == "channel")
                topic = next((n["operand"] for n in p["narrow"] if n["operator"] == "topic"), None)
                sid = self.stream(ch)["stream_id"]
                if self.me_id not in self.subs[sid] and self.users[self.me_id]["is_bot"]:
                    return 400, {"result": "error", "code": "BAD_REQUEST", "msg": "Invalid channel"}
                msgs = [m for m in self.messages if m["stream_id"] == sid and (topic is None or m["subject"] == topic)]
                return ok(messages=copy.deepcopy(msgs[-p["num_before"]:]))
        if method == "POST" and path == "register":
            qid = f"q{next(self._ids)}"
            self.queues.add(qid)
            return ok(queue_id=qid, **{f"realm_{k}": copy.deepcopy(v) for k, v in self.realm.items()})
        if method == "DELETE" and path == "events":
            self.queues.discard(p["queue_id"])
            return ok()
        if method == "PATCH" and path == "realm":
            if self.users[self.me_id]["role"] > 200:
                return 400, {"result": "error", "code": "BAD_REQUEST", "msg": "Must be an organization administrator"}
            for k, v in p.items():
                if k in OWNER_ONLY_REALM and self.users[self.me_id]["role"] != 100:
                    return 400, {"result": "error", "code": "BAD_REQUEST", "msg": "Must be an organization owner"}
                if v.get("old") != self.realm[k]:
                    return 400, {"result": "error", "code": "EXPECTATION_MISMATCH", "msg": "old mismatch"}
                self.realm[k] = v["new"]
            return ok()
        if method == "POST":
            if path == "user_groups/create":
                if any(g["name"] == p["name"] for g in self.groups.values()):
                    return 400, {"result": "error", "code": "BAD_REQUEST", "msg": "User group already exists"}
                gid = next(self._ids)
                self.groups[gid] = {"id": gid, "name": p["name"], "description": p["description"],
                                    "members": list(p["members"]), "direct_subgroup_ids": [],
                                    "is_system_group": False, "deactivated": False}
                creator = {"direct_members": [self.me_id], "direct_subgroups": []}
                defaults = {"can_manage_group": creator, "can_add_members_group": creator,
                            "can_join_group": self.gid["role:nobody"], "can_leave_group": self.gid["role:everyone"],
                            "can_mention_group": self.gid["role:everyone"],
                            "can_remove_members_group": self.gid["role:nobody"]}
                for k, d in defaults.items():
                    self.groups[gid][k] = p.get(k, d)
                return ok(group_id=gid)
            if m := re.fullmatch(r"user_groups/(\d+)/members", path):
                g = self.groups[int(m[1])]
                g["members"] = sorted(set(g["members"]) | set(p.get("add", [])))
                return ok()
            if path == "channels/create":
                if any(s["name"] == p["name"] for s in self.streams.values()):
                    return 400, {"result": "error", "code": "CHANNEL_ALREADY_EXISTS", "msg": "exists"}
                perms = {k: v for k, v in p.items() if k.startswith("can_")}
                sid = self.add_stream(p["name"], p["description"], subscribers=p["subscribers"],
                                      invite_only=p.get("invite_only", False), permissions=perms)
                self.streams[sid]["history_public_to_subscribers"] = p.get("history_public_to_subscribers", True)
                return ok(id=sid)
            if path == "users/me/subscriptions":
                for s in p["subscriptions"]:
                    self.subs[self.stream(s["name"])["stream_id"]].update(p["principals"])
                return ok(subscribed={}, already_subscribed={})
            if path == "messages":
                sid = self.stream(p["to"])["stream_id"]
                mid = next(self._ids)
                u = self.users[self.me_id]
                self.messages.append({"id": mid, "stream_id": sid, "subject": p["topic"], "content": p["content"],
                                      "sender_id": u["user_id"], "sender_full_name": u["full_name"],
                                      "sender_email": u["email"], "timestamp": 1_800_000_000 + mid})
                return ok(id=mid)
        if method == "PATCH":
            if m := re.fullmatch(r"streams/(\d+)", path):
                s = self.streams[int(m[1])]
                for k, v in p.items():
                    if isinstance(v, dict) and "new" in v:
                        if v.get("old") != s.get(k):
                            return 400, {"result": "error", "code": "EXPECTATION_MISMATCH", "msg": "old mismatch"}
                        s[k] = v["new"]
                    elif k == "is_private":
                        s["invite_only"] = v
                    else:
                        s[k] = v
                return ok()
            if m := re.fullmatch(r"user_groups/(\d+)", path):
                g = self.groups[int(m[1])]
                for k, v in p.items():
                    if isinstance(v, dict) and "new" in v:
                        if v.get("old") != g.get(k):
                            return 400, {"result": "error", "code": "EXPECTATION_MISMATCH", "msg": "old mismatch"}
                        g[k] = v["new"]
                    else:
                        g[k] = v
                return ok()
        return 404, {"result": "error", "code": "BAD_REQUEST", "msg": f"fake: unsupported {method} {path}"}
