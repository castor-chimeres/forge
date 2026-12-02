#!/usr/bin/env python3
"""Reconcile the Forge Zulip workspace with infrastructure/zulip/*.yaml (EXP-001).

Commands:
  inventory  Print the observed state (read-only; human emails masked).
  plan       Show what apply would do (read-only).
  apply      Show the plan, ask for confirmation, then create/add only.
  drift      Exit 2 if the server differs from the declaration (read-only).

Realm permissions can only be read through POST /register, which allocates a
transient event queue (deleted immediately, no persistent change). `plan` and
`inventory` skip them unless --with-realm; `drift` and `apply` always read them.

Exit codes: 0 ok, 1 error, 2 changes/drift, 3 precondition failed,
4 unsupported server, 5 authentication failure.
See docs/experiments/EXP-001.md for the runbook.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

from forge_zulip import client as zc  # noqa: E402
from forge_zulip import config as cfg  # noqa: E402
from forge_zulip import reconcile as rc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def open_client(desired: cfg.Desired, args: argparse.Namespace, *, read_only: bool,
                with_realm: bool = False) -> zc.Zulip:
    if args.credentials:
        path = Path(args.credentials)
    else:
        ident = desired.identity(desired.organization["credentials"]["administrator_identity"])
        path = zc.credentials_dir(desired.organization) / str(ident.credentials)
    creds = zc.load_zuliprc(path)
    if creds.site.rstrip("/") != desired.url:
        raise zc.PreconditionFailed(f"credentials site {creds.site!r} differs from configured {desired.url!r}")
    transport = zc.HttpTransport(creds, ca_bundle=zc.resolve_ca_bundle(args.ca_bundle))
    return zc.Zulip(transport, read_only=read_only, allow_ephemeral_queue=with_realm)


def confirm(args: argparse.Namespace) -> bool:
    if args.yes:
        return True
    if not sys.stdin.isatty():
        print("Refusing to apply without confirmation (non-interactive; use --yes after reviewing the plan).", file=sys.stderr)
        return False
    return input("\nType 'apply' to execute the changes above: ").strip() == "apply"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["inventory", "plan", "apply", "drift"])
    p.add_argument("--config-dir", default=str(ROOT / "infrastructure" / "zulip"))
    p.add_argument("--credentials", help="zuliprc to use (default: administrator identity's file)")
    p.add_argument("--ca-bundle", help="CA bundle for TLS verification (default: $ZULIP_CA_BUNDLE, then system store)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--yes", action="store_true", help="apply without interactive confirmation")
    p.add_argument("--allow-permission-changes", action="store_true",
                   help="also apply permission/access changes on existing resources")
    p.add_argument("--allow-partial", action="store_true", help="apply even if some items are blocked")
    p.add_argument("--with-realm", action="store_true",
                   help="also read realm permissions (transient event queue); implied by drift and apply")
    args = p.parse_args(argv)

    try:
        desired = cfg.load(args.config_dir)
        with_realm = args.with_realm or args.command in ("drift", "apply")
        if args.command == "apply":
            ro = open_client(desired, args, read_only=True, with_realm=True)
            plan = rc.build_plan(desired, rc.observe(ro, desired, with_realm=True))
            print(rc.render(plan, read_only=True))
            pending = plan.changes or (args.allow_permission_changes and plan.of("permission"))
            if not pending:
                print("\nNothing to apply.")
                return zc.EXIT_OK
            if not confirm(args):
                return zc.EXIT_ERROR
            api = open_client(desired, args, read_only=False)
            _, after = rc.apply(api, desired, allow_permission_changes=args.allow_permission_changes,
                                allow_partial=args.allow_partial)
            print(f"\nApplied {len(api.writes)} write(s). Post-apply plan:\n")
            print(rc.render(after, read_only=False))
            return zc.EXIT_OK

        api = open_client(desired, args, read_only=True, with_realm=with_realm)
        obs = rc.observe(api, desired, with_realm=with_realm)
        if args.command == "inventory":
            inv = rc.inventory(obs)
            print(json.dumps(inv, indent=2, ensure_ascii=False) if args.json
                  else yaml.safe_dump(inv, allow_unicode=True, sort_keys=False))
            return zc.EXIT_OK
        plan = rc.build_plan(desired, obs)
        print(json.dumps(plan.to_dict(), indent=2, ensure_ascii=False) if args.json else rc.render(plan, read_only=True))
        if args.command == "drift":
            if plan.has_drift:
                print("\nDRIFT: the server differs from the declaration.", file=sys.stderr)
                return zc.EXIT_CHANGES
            print("\nNo drift.")
        return zc.EXIT_OK
    except zc.ForgeZulipError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.exit_code


if __name__ == "__main__":
    sys.exit(main())
