"""Observe -> diff -> plan -> (apply) for the Forge Zulip workspace (EXP-001).

Invariants enforced here (tested in tests/zulip):
- plan/drift/inventory run on a read-only client: no write can reach the server
  (sole, explicit exception: the transient event queue needed to read realm
  settings, see client.EPHEMERAL_QUEUE_CALLS);
- apply only creates or adds; it never deletes, deactivates, unsubscribes or
  removes members;
- permission/access differences on existing resources and on the realm are never
  applied silently: they are listed separately and require allow_permission_changes;
- owner-only realm settings are reported as manual items, never attempted by a
  non-owner identity;
- every mechanism is gated by the feature level at which it was verified;
- apply re-observes after writing and fails if the state did not converge.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .client import PreconditionFailed, Unsupported, Zulip
from .config import BOT_TYPES, REALM_OWNER_ONLY_KEYS, ROLES, Channel, Desired, Group

ROLE_NAMES = {v: k for k, v in ROLES.items()}

# Mechanism -> minimal Zulip feature level (from the installed OpenAPI "Changes" notes).
MECHANISMS = {
    "GET /streams?include_all": 356,
    "POST /channels/create": 417,
    "channel can_send_message_group": 333,
    "channel can_subscribe_group": 357,
    "user group can_manage_group": 283,
    "user group can_remove_members_group": 324,
    "realm can_create_public_channel_group": 264,
    "realm can_create_private_channel_group": 266,
    "realm can_create_web_public_channel_group": 280,
    "realm can_create_groups / can_manage_all_groups": 299,
    "realm can_invite_users_group": 321,
    "realm can_add_subscribers_group": 341,
    "realm can_create_bots_group / can_create_write_only_bots_group": 344,
}

OWNER_ONLY_UI = ("set it as an organization owner in the web UI "
                 "(Organization settings → Organization permissions), or run apply with owner credentials")


# --------------------------------------------------------------------------- observe

@dataclass
class Observed:
    server: dict[str, Any]
    me: dict[str, Any]
    users: list[dict[str, Any]]
    groups: dict[str, dict[str, Any]]           # by name
    group_names: dict[int, str]                  # id -> name
    channels: dict[str, dict[str, Any]]          # by name
    realm: dict[str, dict[str, Any]] | None = None   # setting -> {"raw", "names"}; None if not read


def setting_names(raw: Any, names: dict[int, str]) -> list[str]:
    """Normalize a group-setting value (int or {direct_members, direct_subgroups})
    into a sorted list of group names, plus "user:<id>" for direct members."""
    if isinstance(raw, int):
        return [names.get(raw, f"group#{raw}")]
    if isinstance(raw, dict):
        out = [names.get(s, f"group#{s}") for s in raw.get("direct_subgroups", [])]
        out += [f"user:{m}" for m in raw.get("direct_members", [])]
        return sorted(out)
    return [f"unknown:{raw!r}"]


def show(v: list[str] | None) -> str:
    if v is None:
        return "unset"
    return v[0] if len(v) == 1 else "[" + ", ".join(v) + "]"


def check_feature_level(server: dict[str, Any], desired: Desired) -> None:
    fl = int(server.get("zulip_feature_level", 0))
    if fl < desired.min_feature_level:
        raise Unsupported(
            f"server feature level {fl} (Zulip {server.get('zulip_version')}) is below the verified "
            f"minimum {desired.min_feature_level}; refusing to run"
        )
    missing = [m for m, need in MECHANISMS.items() if fl < need]
    if missing:
        raise Unsupported(f"server feature level {fl} lacks: {', '.join(missing)}")


def observe_realm(api: Zulip, desired: Desired, names: dict[int, str]) -> dict[str, dict[str, Any]]:
    reg = api.post("register", {"event_types": ["realm"], "fetch_event_types": ["realm"],
                                "apply_markdown": False, "client_gravatar": False})
    try:
        out: dict[str, dict[str, Any]] = {}
        for k in desired.realm_permissions:
            raw = reg.get(f"realm_{k}")
            if raw is None:
                raise Unsupported(f"server does not expose realm setting {k!r}")
            out[k] = {"raw": raw, "names": setting_names(raw, names)}
        return out
    finally:
        if reg.get("queue_id"):
            api.delete("events", {"queue_id": reg["queue_id"]})


def observe(api: Zulip, desired: Desired, *, with_realm: bool = False) -> Observed:
    server = api.get("server_settings")
    check_feature_level(server, desired)
    realm_url = str(server.get("realm_url") or server.get("realm_uri", "")).rstrip("/")
    if realm_url != desired.url:
        raise PreconditionFailed(f"server realm URL {realm_url!r} differs from configured {desired.url!r}")
    expected_name = desired.organization.get("organization", {}).get("name")
    if expected_name and server.get("realm_name") != expected_name:
        raise PreconditionFailed(f"organization name {server.get('realm_name')!r} differs from configured {expected_name!r}")

    me = api.get("users/me")
    users = api.get("users")["members"]
    groups_raw = api.get("user_groups", {"include_deactivated_groups": True})["user_groups"]
    names = {g["id"]: g["name"] for g in groups_raw}
    groups: dict[str, dict[str, Any]] = {}
    for g in groups_raw:
        settings = {k: g[k] for k in g if k.startswith("can_")}
        groups[g["name"]] = {
            "id": g["id"],
            "description": g.get("description", ""),
            "members": sorted(g.get("members", [])),
            "subgroups": sorted(g.get("direct_subgroup_ids", [])),
            "is_system_group": g.get("is_system_group", False),
            "deactivated": g.get("deactivated", False),
            "settings_raw": settings,
            "settings": {k: setting_names(v, names) for k, v in settings.items()},
        }

    is_admin = me.get("role", 400) <= ROLES["administrator"]
    params: dict[str, Any] = {"exclude_archived": False, "include_web_public": True}
    if is_admin:
        params["include_all"] = True
    streams = api.get("streams", params)["streams"]
    channels: dict[str, dict[str, Any]] = {}
    for s in streams:
        subs = api.get(f"streams/{s['stream_id']}/members")["subscribers"]
        settings = {k: s[k] for k in s if k.startswith("can_") and k.endswith("_group")}
        channels[s["name"]] = {
            "stream_id": s["stream_id"],
            "description": s.get("description", ""),
            "invite_only": s.get("invite_only", False),
            "is_web_public": s.get("is_web_public", False),
            "history_public_to_subscribers": s.get("history_public_to_subscribers", True),
            "is_archived": s.get("is_archived", False),
            "settings_raw": settings,
            "settings": {k: setting_names(v, names) for k, v in settings.items()},
            "subscribers": sorted(subs),
        }
    realm = observe_realm(api, desired, names) if with_realm and desired.realm_permissions else None
    return Observed(server, me, users, groups, names, channels, realm)


# --------------------------------------------------------------------------- plan

CHANGE_CATEGORIES = ("create", "update", "membership", "subscription")


@dataclass
class Item:
    category: str   # create | update | membership | subscription | permission | manual | drift | blocked | info
    action: str
    target: str
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Plan:
    header: dict[str, Any]
    items: list[Item]

    def of(self, *cats: str) -> list[Item]:
        return [i for i in self.items if i.category in cats]

    @property
    def changes(self) -> list[Item]:
        return self.of(*CHANGE_CATEGORIES)

    @property
    def has_drift(self) -> bool:
        return bool(self.of(*CHANGE_CATEGORIES, "permission", "manual", "drift", "blocked"))

    def to_dict(self) -> dict[str, Any]:
        return {"header": self.header, "items": [asdict(i) for i in self.items]}


def resolve_identities(desired: Desired, obs: Observed) -> tuple[dict[str, dict[str, Any]], list[Item]]:
    resolved: dict[str, dict[str, Any]] = {}
    items: list[Item] = []
    for ident in desired.identities:
        if "role" in ident.match:
            role = ROLES[ident.match["role"]]
            cands = [u for u in obs.users if u.get("role") == role and not u.get("is_bot") and u.get("is_active", True)]
        else:
            local = f"{ident.match['bot_short_name']}-bot"
            cands = [u for u in obs.users if u.get("is_bot") and u.get("email", "").split("@")[0] == local]
        if not cands:
            how = ("manual bot bootstrap required (docs/experiments/EXP-001.md, 'Bootstrap')"
                   if ident.kind != "human" else "no matching human user")
            items.append(Item("blocked", "missing identity", ident.id, how))
            continue
        if len(cands) > 1:
            items.append(Item("blocked", "ambiguous identity", ident.id, f"{len(cands)} users match {ident.match}"))
            continue
        u = cands[0]
        if not u.get("is_active", True):
            items.append(Item("blocked", "deactivated identity", ident.id, "reactivation is a manual decision"))
            continue
        if ident.kind != "human" and ident.bot_type and u.get("bot_type") != BOT_TYPES[ident.bot_type]:
            items.append(Item("drift", "bot type", ident.id, f"observed bot_type={u.get('bot_type')}, declared {ident.bot_type}"))
        if ident.expected_role and u.get("role") != ROLES[ident.expected_role]:
            items.append(Item("drift", "role", ident.id,
                              f"observed {ROLE_NAMES.get(u.get('role'), u.get('role'))}, declared {ident.expected_role} "
                              "(roles are never changed by the reconciler)"))
        if ident.full_name and u.get("full_name") != ident.full_name:
            items.append(Item("drift", "full name", ident.id, f"observed {u.get('full_name')!r}, declared {ident.full_name!r}"))
        resolved[ident.id] = u
    return resolved, items


def _perms(perms: dict[str, list[str]]) -> str:
    return " ".join(f"{k}={show(v)}" for k, v in sorted(perms.items()))


def build_plan(desired: Desired, obs: Observed) -> Plan:
    items: list[Item] = []
    resolved, id_items = resolve_identities(desired, obs)
    items += id_items
    uid = {k: v["user_id"] for k, v in resolved.items()}

    # Groups
    for g in desired.groups:
        cur = obs.groups.get(g.name)
        want_members = [m for m in g.members if m in uid]
        unresolved = [m for m in g.members if m not in uid]
        if unresolved:
            items.append(Item("info", "deferred members", g.name, f"unresolved identities {unresolved} (see blocked)"))
        if cur is None:
            items.append(Item("create", "create group", g.name, f"members={want_members} {_perms(g.permissions)}",
                              {"group": g.name, "members": want_members}))
            continue
        if cur["is_system_group"]:
            items.append(Item("blocked", "name clash", g.name, "a system group has this name"))
            continue
        if cur["deactivated"]:
            items.append(Item("blocked", "deactivated group", g.name, "reactivation is a manual decision"))
            continue
        if cur["description"] != g.description:
            items.append(Item("update", "update group description", g.name, f"{cur['description']!r} -> {g.description!r}",
                              {"group": g.name}))
        missing = [m for m in want_members if uid[m] not in cur["members"]]
        if missing:
            items.append(Item("membership", "add group members", g.name, f"add {missing}",
                              {"group": g.name, "add": missing}))
        declared_ids = {uid[m] for m in want_members}
        extra = [u for u in cur["members"] if u not in declared_ids]
        if extra:
            items.append(Item("drift", "undeclared group members", g.name, f"user ids {extra} (never removed automatically)"))
        for k, v in sorted(g.permissions.items()):
            if cur["settings"].get(k) != v:
                items.append(Item("permission", "group permission", f"{g.name}.{k}",
                                  f"{show(cur['settings'].get(k))} -> {show(v)}",
                                  {"group": g.name, "setting": k, "value": v}))

    # Realm permissions
    if desired.realm_permissions:
        if obs.realm is None:
            items.append(Item("info", "realm permissions not checked", "realm",
                              "reading them needs a transient event queue; use --with-realm (make zulip-drift does)"))
        else:
            is_owner = obs.me.get("role") == ROLES["owner"]
            for k, v in sorted(desired.realm_permissions.items()):
                cur = obs.realm[k]["names"]
                if cur == v:
                    continue
                if k in REALM_OWNER_ONLY_KEYS and not is_owner:
                    items.append(Item("manual", "owner-only realm permission", f"realm.{k}",
                                      f"{show(cur)} -> {show(v)}; {OWNER_ONLY_UI}", {"realm": True, "setting": k, "value": v}))
                else:
                    items.append(Item("permission", "realm permission", f"realm.{k}", f"{show(cur)} -> {show(v)}",
                                      {"realm": True, "setting": k, "value": v}))

    # Channels
    subscribers_by_channel: dict[str, list[str]] = {}
    for ident in desired.identities:
        if ident.id in uid:
            for ch in ident.subscriptions:
                subscribers_by_channel.setdefault(ch, []).append(ident.id)

    managed = {c.name for c in desired.channels}
    for c in desired.channels:
        cur = obs.channels.get(c.name)
        want_subs = subscribers_by_channel.get(c.name, [])
        if cur is None:
            items.append(Item("create", "create channel", c.name,
                              f"private={c.access['invite_only']} web_public={c.access['is_web_public']} "
                              f"{_perms(c.permissions)} subscribers={want_subs}",
                              {"channel": c.name, "subscribers": want_subs}))
            continue
        if cur["is_archived"]:
            items.append(Item("blocked", "archived channel", c.name, "unarchive manually (manage.py unarchive_channel) or rename"))
            continue
        items.append(Item("info", "adopt channel", c.name, f"existing stream_id={cur['stream_id']}"))
        if cur["description"] != c.description:
            items.append(Item("update", "update channel description", c.name,
                              f"{cur['description']!r} -> {c.description!r}", {"channel": c.name}))
        for k in ("invite_only", "is_web_public", "history_public_to_subscribers"):
            if cur[k] != c.access[k]:
                items.append(Item("permission", "channel access", f"{c.name}.{k}", f"{cur[k]} -> {c.access[k]}",
                                  {"channel": c.name, "setting": k, "value": c.access[k]}))
        for k, v in sorted(c.permissions.items()):
            if cur["settings"].get(k) != v:
                items.append(Item("permission", "channel permission", f"{c.name}.{k}",
                                  f"{show(cur['settings'].get(k))} -> {show(v)}",
                                  {"channel": c.name, "setting": k, "value": v}))
        for ident_id in want_subs:
            if uid[ident_id] not in cur["subscribers"]:
                items.append(Item("subscription", "subscribe", f"{ident_id} -> {c.name}", "",
                                  {"channel": c.name, "identity": ident_id}))

    # Subscriptions to known-but-unmanaged channels (adoption, no channel edits).
    for name in desired.unmanaged_channels:
        cur = obs.channels.get(name)
        for ident_id in subscribers_by_channel.get(name, []):
            if cur is not None and uid[ident_id] not in cur["subscribers"]:
                items.append(Item("subscription", "subscribe", f"{ident_id} -> {name}", "",
                                  {"channel": name, "identity": ident_id}))

    # Non-human identities subscribed to undeclared channels.
    for ident in desired.identities:
        if ident.kind == "human" or ident.id not in uid:
            continue
        for name, cur in obs.channels.items():
            if uid[ident.id] in cur["subscribers"] and name not in ident.subscriptions:
                items.append(Item("drift", "undeclared subscription", f"{ident.id} -> {name}", "never unsubscribed automatically"))

    known = managed | set(desired.unmanaged_channels)
    for name in sorted(set(obs.channels) - known):
        items.append(Item("info", "unknown channel", name, "exists on server, not declared; left untouched"))

    me = obs.me
    header = {
        "server": desired.url,
        "zulip_version": obs.server.get("zulip_version"),
        "feature_level": obs.server.get("zulip_feature_level"),
        "acting_identity": me.get("email"),
        "acting_role": ROLE_NAMES.get(me.get("role"), me.get("role")),
        "realm_permissions_checked": obs.realm is not None,
    }
    return Plan(header, items)


SYMBOL = {"create": "+", "update": "~", "membership": "+", "subscription": "+", "permission": "!",
          "manual": "✋", "drift": "≠", "blocked": "✗", "info": "·"}
SECTIONS = [
    ("Changes applied by `apply`", CHANGE_CATEGORIES),
    ("Permission/access changes — NOT applied without --allow-permission-changes", ("permission",)),
    ("Manual — owner-only, outside the reconciler's authority", ("manual",)),
    ("Drift — reported, never auto-corrected", ("drift",)),
    ("Blocked — manual action required", ("blocked",)),
    ("Info", ("info",)),
]


def render(plan: Plan, *, read_only: bool) -> str:
    h = plan.header
    out = [f"Zulip plan — {h['server']} (Zulip {h['zulip_version']}, feature level {h['feature_level']})",
           f"Acting identity: {h['acting_identity']} ({h['acting_role']})"]
    if read_only:
        out.append("Mode: read-only — no write was sent to the server"
                   + (" (realm settings read through a transient event queue, deleted)." if h.get("realm_permissions_checked") else "."))
    for title, cats in SECTIONS:
        its = plan.of(*cats)
        out.append(f"\n{title} ({len(its)}):")
        if not its:
            out.append("  (none)")
        for i in its:
            out.append(f"  {SYMBOL[i.category]} {i.action}: {i.target}" + (f" — {i.detail}" if i.detail else ""))
    out.append(f"\nSummary: {len(plan.changes)} change(s), {len(plan.of('permission'))} permission change(s), "
               f"{len(plan.of('manual'))} manual, {len(plan.of('drift'))} drift, {len(plan.of('blocked'))} blocked.")
    return "\n".join(out)


# --------------------------------------------------------------------------- apply

def group_value(obs: Observed, names: list[str]) -> int | dict[str, list[int]]:
    """Desired group names -> Zulip group-setting value (id, or anonymous group)."""
    ids = []
    for n in names:
        g = obs.groups.get(n)
        if g is None:
            raise PreconditionFailed(f"group {n!r} not found on server")
        ids.append(int(g["id"]))
    return ids[0] if len(ids) == 1 else {"direct_members": [], "direct_subgroups": sorted(ids)}


def apply(api: Zulip, desired: Desired, *, allow_permission_changes: bool = False,
          allow_partial: bool = False, log=print) -> tuple[Plan, Plan]:
    if api.read_only:
        raise PreconditionFailed("apply requires a writable client")
    obs = observe(api, desired, with_realm=True)
    if obs.me.get("role", 400) > ROLES["administrator"]:
        raise PreconditionFailed(f"acting identity {obs.me.get('email')} is not an organization administrator")
    plan = build_plan(desired, obs)
    if plan.of("blocked") and not allow_partial:
        raise PreconditionFailed("plan contains blocked items; resolve them or pass --allow-partial")

    resolved, _ = resolve_identities(desired, obs)
    uid = {k: v["user_id"] for k, v in resolved.items()}
    groups = {g.name: g for g in desired.groups}
    channels = {c.name: c for c in desired.channels}

    # 1. groups (channels and realm settings reference them)
    for it in plan.of("create"):
        if it.action == "create group":
            g: Group = groups[it.data["group"]]
            params: dict[str, Any] = {"name": g.name, "description": g.description,
                                      "members": [uid[m] for m in it.data["members"]]}
            for k, v in g.permissions.items():
                params[k] = group_value(obs, v)
            api.post("user_groups/create", params)
            log(f"created group {g.name}")
    obs = observe(api, desired)
    for it in plan.of("update", "membership"):
        if it.action == "update group description":
            gid = obs.groups[it.data["group"]]["id"]
            api.patch(f"user_groups/{gid}", {"description": groups[it.data["group"]].description})
            log(f"updated group description {it.target}")
        elif it.action == "add group members":
            gid = obs.groups[it.data["group"]]["id"]
            api.post(f"user_groups/{gid}/members", {"add": [uid[m] for m in it.data["add"]]})
            log(f"added members to {it.target}: {it.data['add']}")

    # 2. channels
    for it in plan.of("create"):
        if it.action == "create channel":
            c: Channel = channels[it.data["channel"]]
            params = {"name": c.name, "description": c.description,
                      "subscribers": [uid[s] for s in it.data["subscribers"]], "announce": False,
                      **c.access}
            for k, v in c.permissions.items():
                params[k] = group_value(obs, v)
            api.post("channels/create", params)
            log(f"created channel {c.name}")
    for it in plan.of("update"):
        if it.action == "update channel description":
            sid = obs.channels[it.data["channel"]]["stream_id"]
            api.patch(f"streams/{sid}", {"description": channels[it.data["channel"]].description})
            log(f"updated channel description {it.target}")

    # 3. subscriptions to existing channels
    for it in plan.of("subscription"):
        api.post("users/me/subscriptions", {"subscriptions": [{"name": it.data["channel"]}],
                                            "principals": [uid[it.data["identity"]]]})
        log(f"subscribed {it.target}")

    # 4. permission changes, only on explicit request, guarded by "old" values
    if allow_permission_changes:
        obs = observe(api, desired, with_realm=True)
        for it in build_plan(desired, obs).of("permission"):
            d = it.data
            if d.get("realm"):
                api.patch("realm", {d["setting"]: {"new": group_value(obs, d["value"]),
                                                   "old": obs.realm[d["setting"]]["raw"]}})
            elif "channel" in d:
                cur = obs.channels[d["channel"]]
                if d["setting"] in ("invite_only", "is_web_public", "history_public_to_subscribers"):
                    key = "is_private" if d["setting"] == "invite_only" else d["setting"]
                    api.patch(f"streams/{cur['stream_id']}", {key: d["value"]})
                else:
                    api.patch(f"streams/{cur['stream_id']}", {d["setting"]: {
                        "new": group_value(obs, d["value"]), "old": cur["settings_raw"][d["setting"]]}})
            else:
                cur = obs.groups[d["group"]]
                api.patch(f"user_groups/{cur['id']}", {d["setting"]: {
                    "new": group_value(obs, d["value"]), "old": cur["settings_raw"][d["setting"]]}})
            log(f"changed permission {it.target}: {it.detail}")

    after = build_plan(desired, observe(api, desired, with_realm=True))
    if after.changes:
        raise PreconditionFailed("state did not converge after apply: " +
                                 "; ".join(f"{i.action} {i.target}" for i in after.changes))
    if allow_permission_changes and after.of("permission"):
        raise PreconditionFailed("permission changes did not converge: " +
                                 "; ".join(i.target for i in after.of("permission")))
    return plan, after


# --------------------------------------------------------------------------- inventory

def _mask(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:2]}***@{domain}"


def inventory(obs: Observed) -> dict[str, Any]:
    """Observed state, safe to print/store: no keys, human emails masked."""
    return {
        "server": {k: obs.server.get(k) for k in ("zulip_version", "zulip_feature_level", "realm_name", "realm_url")},
        "acting_identity": {"email": obs.me.get("email"), "role": ROLE_NAMES.get(obs.me.get("role"))},
        "users": [{
            "user_id": u["user_id"], "full_name": u.get("full_name"),
            "email": u.get("email") if u.get("is_bot") else _mask(u.get("email", "")),
            "is_bot": u.get("is_bot"), "bot_type": u.get("bot_type"),
            "role": ROLE_NAMES.get(u.get("role"), u.get("role")), "is_active": u.get("is_active", True),
        } for u in sorted(obs.users, key=lambda u: u["user_id"])],
        "groups": {n: {k: v for k, v in g.items() if k != "settings_raw"} for n, g in sorted(obs.groups.items())},
        "channels": {n: {k: v for k, v in c.items() if k != "settings_raw"} for n, c in sorted(obs.channels.items())},
        "realm_permissions": ({k: v["names"] for k, v in sorted(obs.realm.items())} if obs.realm is not None else "not read"),
    }
