#!/usr/bin/env python3
"""Act in Zulip under a persistent agent identity — one bounded action per call.

This is the only Zulip access given to conversational agents in EXP-001.
It is model-independent: whatever model/session drives the agent calls this
tool with the identity's own credentials. It runs one action and exits
(no loop, no daemon), and refuses to run with administrative credentials.

  zulip-agent.py --identity castor whoami
  zulip-agent.py --identity castor read --channel forge --topic "EXP-001" [--limit 20]
  zulip-agent.py --identity castor post --channel forge --topic "EXP-001" --message-file reply.md
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from forge_zulip import client as zc  # noqa: E402
from forge_zulip import config as cfg  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MAX_LIMIT = 100
MAX_CONTENT = 10_000


def open_agent(desired: cfg.Desired, identity: str, ca_bundle: str | None,
               transport: zc.Transport | None = None) -> tuple[cfg.Identity, zc.Zulip, dict]:
    ident = desired.identity(identity)
    if ident.kind != "agent":
        raise zc.PreconditionFailed(f"identity {identity!r} is a {ident.kind}, not a conversational agent")
    if transport is None:
        creds = zc.load_zuliprc(zc.credentials_dir(desired.organization) / str(ident.credentials))
        if creds.site.rstrip("/") != desired.url:
            raise zc.PreconditionFailed(f"credentials site {creds.site!r} differs from {desired.url!r}")
        transport = zc.HttpTransport(creds, ca_bundle=zc.resolve_ca_bundle(ca_bundle))
    api = zc.Zulip(transport, read_only=False)
    me = api.get("users/me")
    expected_local = f"{ident.match['bot_short_name']}-bot"
    if not me.get("is_bot") or me.get("email", "").split("@")[0] != expected_local:
        raise zc.PreconditionFailed(f"credentials do not belong to identity {identity!r} ({expected_local})")
    if me.get("role", 400) <= cfg.ROLES["moderator"]:
        raise zc.PreconditionFailed(f"identity {identity!r} holds an administrative role; refusing (agents must not administer)")
    return ident, api, me


def narrow(channel: str, topic: str | None) -> list[dict[str, str]]:
    n = [{"operator": "channel", "operand": channel}]
    if topic:
        n.append({"operator": "topic", "operand": topic})
    return n


def main(argv: list[str] | None = None, transport: zc.Transport | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--identity", required=True)
    p.add_argument("--config-dir", default=str(ROOT / "infrastructure" / "zulip"))
    p.add_argument("--ca-bundle")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("whoami")
    r = sub.add_parser("read")
    r.add_argument("--channel", required=True)
    r.add_argument("--topic")
    r.add_argument("--limit", type=int, default=20)
    r.add_argument("--json", action="store_true")
    w = sub.add_parser("post")
    w.add_argument("--channel", required=True)
    w.add_argument("--topic", required=True)
    g = w.add_mutually_exclusive_group(required=True)
    g.add_argument("--message")
    g.add_argument("--message-file")
    args = p.parse_args(argv)

    try:
        desired = cfg.load(args.config_dir)
        ident, api, me = open_agent(desired, args.identity, args.ca_bundle, transport)
        if args.command == "whoami":
            print(json.dumps({"identity": ident.id, "user_id": me["user_id"], "email": me["email"],
                              "full_name": me.get("full_name"), "role": me.get("role"),
                              "declared_subscriptions": ident.subscriptions}, ensure_ascii=False, indent=2))
            return zc.EXIT_OK
        if args.channel not in ident.subscriptions:
            raise zc.PreconditionFailed(f"channel {args.channel!r} is not declared for identity {ident.id!r}")
        if args.command == "read":
            limit = max(1, min(args.limit, MAX_LIMIT))
            data = api.get("messages", {"anchor": "newest", "num_before": limit, "num_after": 0,
                                        "narrow": narrow(args.channel, args.topic), "apply_markdown": False})
            msgs = [{"id": m["id"], "sender": m["sender_full_name"], "sender_email": m["sender_email"],
                     "sender_id": m["sender_id"], "topic": m.get("subject"),
                     "time": dt.datetime.fromtimestamp(m["timestamp"], dt.timezone.utc).isoformat(),
                     "content": m["content"]} for m in data["messages"]]
            if args.json:
                print(json.dumps(msgs, ensure_ascii=False, indent=2))
            else:
                for m in msgs:
                    print(f"--- #{m['id']} {m['time']} {m['sender']} <{m['sender_email']}> [{m['topic']}]\n{m['content']}\n")
            return zc.EXIT_OK
        content = args.message if args.message is not None else Path(args.message_file).read_text(encoding="utf-8")
        if not content.strip() or len(content) > MAX_CONTENT:
            raise zc.PreconditionFailed(f"message must be non-empty and at most {MAX_CONTENT} characters")
        res = api.post("messages", {"type": "stream", "to": args.channel, "topic": args.topic, "content": content})
        print(json.dumps({"posted_message_id": res["id"], "identity": ident.id, "channel": args.channel,
                          "topic": args.topic}, ensure_ascii=False))
        return zc.EXIT_OK
    except zc.ForgeZulipError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.exit_code


if __name__ == "__main__":
    sys.exit(main())
