"""
Fill Episodic.search_text (normalize_for_search of the content) and create the
fulltext index over it. Idempotent; safe to run at any time.

    docker exec graphiti python -m app.tools.backfill_search_text          # only missing
    docker exec graphiti python -m app.tools.backfill_search_text --all    # recompute all
"""
import asyncio
import sys

from neo4j import AsyncGraphDatabase

from app.core.config import settings
from app.services.retrieval import INDEX_NAME, normalize_for_search


async def _write(driver, rows) -> int:
    await driver.execute_query(
        "UNWIND $rows AS row MATCH (e:Episodic {uuid: row.u}) "
        "SET e.search_text = row.t",
        rows=rows,
    )
    return len(rows)


async def main_async(all_episodes: bool = False, batch: int = 200) -> None:
    driver = AsyncGraphDatabase.driver(
        settings.NEO4J_URI, auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD)
    )
    try:
        await driver.execute_query(
            f"CREATE FULLTEXT INDEX {INDEX_NAME} IF NOT EXISTS "
            "FOR (e:Episodic) ON EACH [e.search_text]"
        )
        print(f"index {INDEX_NAME} ensured")
        total = 0
        if all_episodes:
            skip = 0
            while True:
                res = await driver.execute_query(
                    "MATCH (e:Episodic) RETURN e.uuid AS u, e.content AS c "
                    "ORDER BY e.uuid SKIP $skip LIMIT $n",
                    skip=skip, n=batch,
                )
                if not res.records:
                    break
                rows = [{"u": r["u"], "t": normalize_for_search(r["c"] or "")} for r in res.records]
                total += await _write(driver, rows)
                print(f"rewritten {total}")
                skip += len(rows)
                if len(rows) < batch:
                    break
        else:
            while True:
                res = await driver.execute_query(
                    "MATCH (e:Episodic) WHERE e.search_text IS NULL "
                    "RETURN e.uuid AS u, e.content AS c LIMIT $n",
                    n=batch,
                )
                if not res.records:
                    break
                rows = [{"u": r["u"], "t": normalize_for_search(r["c"] or "")} for r in res.records]
                total += await _write(driver, rows)
                print(f"backfilled {total}")
                if len(rows) < batch:
                    break
        print(f"done: {total} episodes")
    finally:
        await driver.close()


def main() -> None:
    asyncio.run(main_async(all_episodes="--all" in sys.argv))


if __name__ == "__main__":
    main()
