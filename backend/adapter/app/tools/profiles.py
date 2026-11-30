"""
Profile administration from the container shell (same rules as the web UI).

  python -m app.tools.profiles list
  python -m app.tools.profiles update GROUP [--name N] [--description D] [--parent GROUP|''] [--preset P]
  python -m app.tools.profiles issue-key GROUP        # prints only the key, to stdout
  python -m app.tools.profiles reset-password         # back to setup mode (new token in the log)
"""
import argparse
import asyncio
import json
import sys


async def main_async(args):
    from app.services.platform import store

    if args.cmd == "list":
        for p in await store.list_profiles():
            print(json.dumps({k: p.get(k) for k in ("group_id", "name", "parent_id", "has_key", "key_prefix")},
                             ensure_ascii=False))
        return
    if args.cmd == "reset-password":
        await store._q("MATCH (c:PlatformConfig {id: 'instance'}) REMOVE c.password_hash")
        print("Password cleared. Restart the container; the new setup token is printed in its log.",
              file=sys.stderr)
        return
    profile = await store.get_by_group(args.group)
    if not profile:
        sys.exit(f"no profile for group {args.group}")
    if args.cmd == "issue-key":
        print(await store.rotate_key(profile["id"]))
        return
    fields = {}
    if args.name is not None:
        fields["name"] = args.name
    if args.description is not None:
        fields["description"] = args.description
    if args.preset is not None:
        fields["preset"] = args.preset
    if args.parent is not None:
        if args.parent:
            parent = await store.get_by_group(args.parent)
            if not parent:
                sys.exit(f"no profile for group {args.parent}")
            fields["parent_id"] = parent["id"]
        else:
            fields["parent_id"] = ""
    updated = await store.update_profile(profile["id"], **fields)
    print(json.dumps({k: updated.get(k) for k in ("group_id", "name", "parent_id")}, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("reset-password")
    k = sub.add_parser("issue-key")
    k.add_argument("group")
    u = sub.add_parser("update")
    u.add_argument("group")
    u.add_argument("--name")
    u.add_argument("--description")
    u.add_argument("--parent")
    u.add_argument("--preset")
    asyncio.run(main_async(p.parse_args()))


if __name__ == "__main__":
    main()
