"""Load and validate the declarative configuration in infrastructure/zulip/."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .client import ForgeZulipError

API_VERSION = "forge.castor-chimeres/v1alpha1"
FILES = {
    "organization": "ZulipOrganization",
    "channels": "ZulipChannels",
    "groups": "ZulipGroups",
    "identities": "ZulipIdentities",
    "permissions": "ZulipPermissions",
}
CHANNEL_PERMISSION_KEYS = {
    "can_send_message_group",
    "can_administer_channel_group",
    "can_add_subscribers_group",
    "can_remove_subscribers_group",
    "can_subscribe_group",
    "can_move_messages_within_channel_group",
    "can_resolve_topics_group",
    "can_delete_any_message_group",
}
CHANNEL_ACCESS_KEYS = ("invite_only", "is_web_public", "history_public_to_subscribers")
GROUP_PERMISSION_KEYS = {
    "can_manage_group",
    "can_add_members_group",
    "can_join_group",
    "can_leave_group",
    "can_mention_group",
    "can_remove_members_group",
}
IDENTITY_KINDS = {"human", "automation", "agent"}
ROLES = {"owner": 100, "administrator": 200, "moderator": 300, "member": 400, "guest": 600}
BOT_TYPES = {"generic": 1}


class ConfigError(ForgeZulipError):
    pass


@dataclass
class Channel:
    name: str
    description: str
    access: dict[str, bool]
    permissions: dict[str, str]


@dataclass
class Group:
    name: str
    description: str
    members: list[str]
    permissions: dict[str, str]


@dataclass
class Identity:
    id: str
    kind: str
    match: dict[str, str]
    subscriptions: list[str]
    full_name: str | None = None
    bot_type: str | None = None
    expected_role: str | None = None
    credentials: str | None = None
    profile: dict[str, Any] = field(default_factory=dict)


@dataclass
class Desired:
    organization: dict[str, Any]
    channels: list[Channel]
    unmanaged_channels: list[str]
    groups: list[Group]
    identities: list[Identity]
    permissions: dict[str, Any]

    def identity(self, ident: str) -> Identity:
        for i in self.identities:
            if i.id == ident:
                return i
        raise ConfigError(f"unknown identity {ident!r}")

    @property
    def min_feature_level(self) -> int:
        return int(self.organization["server"]["min_feature_level"])

    @property
    def url(self) -> str:
        return str(self.organization["server"]["url"]).rstrip("/")


def _load(path: Path, kind: str) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"missing configuration file {path}")
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if data.get("apiVersion") != API_VERSION or data.get("kind") != kind:
        raise ConfigError(f"{path}: expected apiVersion {API_VERSION} and kind {kind}")
    return data


def _check_permission_value(where: str, value: Any, group_names: set[str]) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where}: permission value must be a group name, got {value!r}")
    if value.startswith("role:") or value in group_names:
        return value
    raise ConfigError(f"{where}: unknown group {value!r} (use role:* or a group from groups.yaml)")


def load(config_dir: str | Path) -> Desired:
    d = Path(config_dir)
    raw = {name: _load(d / f"{name}.yaml", kind) for name, kind in FILES.items()}

    org = raw["organization"]
    for key in ("url", "min_feature_level"):
        if key not in org.get("server", {}):
            raise ConfigError(f"organization.yaml: server.{key} is required")

    groups_raw = raw["groups"].get("groups", [])
    group_names = {g["name"] for g in groups_raw}
    if len(group_names) != len(groups_raw):
        raise ConfigError("groups.yaml: duplicate group names")

    ch = raw["channels"]
    defaults = ch.get("defaults", {})
    channels: list[Channel] = []
    seen: set[str] = set()
    for c in ch.get("channels", []):
        name = c["name"]
        if name in seen:
            raise ConfigError(f"channels.yaml: duplicate channel {name!r}")
        seen.add(name)
        access = {k: bool(c.get(k, defaults.get(k, False))) for k in CHANNEL_ACCESS_KEYS}
        if access["is_web_public"]:
            raise ConfigError(f"channels.yaml: {name!r} must not be web-public (internal channels only)")
        perms = {**defaults.get("permissions", {}), **c.get("permissions", {})}
        for k, v in perms.items():
            if k not in CHANNEL_PERMISSION_KEYS:
                raise ConfigError(f"channels.yaml: {name!r}: unsupported permission {k!r}")
            _check_permission_value(f"channels.yaml:{name}.{k}", v, group_names)
        channels.append(Channel(name, c.get("description", ""), access, perms))
    unmanaged = list(ch.get("unmanaged_known", []))
    overlap = seen & set(unmanaged)
    if overlap:
        raise ConfigError(f"channels.yaml: channels both managed and unmanaged: {sorted(overlap)}")

    identities: list[Identity] = []
    ids: set[str] = set()
    for i in raw["identities"].get("identities", []):
        ident = Identity(
            id=i["id"],
            kind=i["kind"],
            match=i.get("match", {}),
            subscriptions=list(i.get("subscriptions", [])),
            full_name=i.get("full_name"),
            bot_type=i.get("bot_type"),
            expected_role=i.get("expected_role"),
            credentials=i.get("credentials"),
            profile=i.get("profile", {}),
        )
        if ident.id in ids:
            raise ConfigError(f"identities.yaml: duplicate id {ident.id!r}")
        ids.add(ident.id)
        if ident.kind not in IDENTITY_KINDS:
            raise ConfigError(f"identities.yaml: {ident.id}: kind must be one of {sorted(IDENTITY_KINDS)}")
        if set(ident.match) - {"role", "bot_short_name"} or len(ident.match) != 1:
            raise ConfigError(f"identities.yaml: {ident.id}: match must be exactly one of role / bot_short_name")
        if ident.kind != "human":
            if "bot_short_name" not in ident.match:
                raise ConfigError(f"identities.yaml: {ident.id}: non-human identities are matched by bot_short_name")
            if ident.bot_type not in BOT_TYPES:
                raise ConfigError(f"identities.yaml: {ident.id}: bot_type must be one of {sorted(BOT_TYPES)}")
            if not ident.credentials or "/" in ident.credentials:
                raise ConfigError(f"identities.yaml: {ident.id}: credentials must be a bare file name")
        if ident.expected_role and ident.expected_role not in ROLES:
            raise ConfigError(f"identities.yaml: {ident.id}: unknown role {ident.expected_role!r}")
        if ident.kind == "agent" and ident.expected_role and ROLES[ident.expected_role] <= ROLES["moderator"]:
            raise ConfigError(f"identities.yaml: {ident.id}: conversational agents must not hold an administrative role")
        for s in ident.subscriptions:
            if s not in seen and s not in unmanaged:
                raise ConfigError(f"identities.yaml: {ident.id}: unknown channel {s!r}")
        identities.append(ident)

    admin = org.get("credentials", {}).get("administrator_identity")
    if admin and admin not in ids:
        raise ConfigError(f"organization.yaml: administrator_identity {admin!r} is not declared")

    groups: list[Group] = []
    for g in groups_raw:
        for m in g.get("members", []):
            if m not in ids:
                raise ConfigError(f"groups.yaml: {g['name']}: unknown identity {m!r}")
        perms = g.get("permissions", {})
        for k, v in perms.items():
            if k not in GROUP_PERMISSION_KEYS:
                raise ConfigError(f"groups.yaml: {g['name']}: unsupported permission {k!r}")
            _check_permission_value(f"groups.yaml:{g['name']}.{k}", v, group_names)
        groups.append(Group(g["name"], g.get("description", ""), list(g.get("members", [])), dict(perms)))

    return Desired(org, channels, unmanaged, groups, identities, raw["permissions"])
