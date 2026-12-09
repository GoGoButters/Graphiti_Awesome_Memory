"""
Rebuild community summaries (topics) for one or all groups.

    docker exec graphiti python -m app.tools.rebuild_communities [GROUP ...] [--backup]

Topics are written in the memory's language (MEMORY_LANGUAGE, default: auto),
rebuilding is unlimited-budget and replaces the group's communities atomically.
"""
import asyncio
import sys
from datetime import datetime

from app.services.graphiti_client import graphiti_client


async def main_async(groups, backup: bool) -> None:
    if backup:
        from app.services.backup_service import backup_service

        path = f"/backups/pre-communities-{datetime.now():%Y%m%d-%H%M%S}.tar.gz"
        stats = await backup_service.write_archive(await backup_service.list_groups(), path)
        print(f"backup: {path} ({stats})")

    targets = groups or await graphiti_client.communities.groups()
    for group_id in targets:
        language = await graphiti_client.communities.language(group_id)
        print(f"{group_id}: rebuilding topics in '{language}' ...", flush=True)
        count = await graphiti_client.communities.full_build(group_id)
        print(f"{group_id}: {count} communities", flush=True)


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    asyncio.run(main_async(args, backup="--backup" in sys.argv))


if __name__ == "__main__":
    main()
