"""
Fill Episodic.search_text (normalize_for_search of the content) and create the
fulltext index over it. Idempotent; safe to run at any time.

    docker exec graphiti python -m app.tools.backfill_search_text
"""
import asyncio
import sys

from neo4j import AsyncGraphDatabase

from app.core.config import settings
from app.services.retrieval import INDEX_NAME, normalize_for_search


async def main_async(batch: int = 200) -> None:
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
        while True:
            res = await driver.execute_query(
                "MATCH (e:Episodic) WHERE e.search_text IS NULL "
                "RETURN e.uuid AS u, e.content AS c LIMIT $n",
                n=batch,
            )
            if not res.records:
                break
            rows = [{"u": r["u"], "t": normalize_for_search(r["c"] or "")} for r in res.records]
            await driver.execute_query(
                "UNWIND $rows AS row MATCH (e:Episodic {uuid: row.u}) "
                "SET e.search_text = row.t",
                rows=rows,
            )
            total += len(rows)
            print(f"backfilled {total}")
            if len(rows) < batch:
                break
        print(f"done: {total} episodes")
    finally:
        await driver.close()


def main() -> None:
    batch = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    asyncio.run(main_async(batch))


if __name__ == "__main__":
    main()
