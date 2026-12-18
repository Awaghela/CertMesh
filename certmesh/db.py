import asyncio
import json
import logging
from pathlib import Path

import asyncpg

from .config import Settings

log = logging.getLogger("certmesh.db")
MIGRATIONS = Path(__file__).parent / "migrations"
MIGRATION_LOCK = 72_001


async def _init(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )


async def connect(settings: Settings, attempts: int = 30) -> asyncpg.Pool:
    """Open a pool, waiting for the database while containers start."""
    for attempt in range(1, attempts + 1):
        try:
            return await asyncpg.create_pool(
                settings.database_url,
                min_size=1,
                max_size=settings.db_pool_size,
                init=_init,
                command_timeout=30,
            )
        except (OSError, asyncpg.CannotConnectNowError, asyncpg.ConnectionDoesNotExistError):
            if attempt == attempts:
                raise
            log.warning("database not ready, retrying (%s/%s)", attempt, attempts)
            await asyncio.sleep(1)
    raise RuntimeError("unreachable")


async def migrate(pool: asyncpg.Pool) -> None:
    """Apply pending SQL files in order. Safe to run from several processes at once."""
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", MIGRATION_LOCK)
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations"
            " (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name not in done:
                await conn.execute(path.read_text())
                await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", path.name)
                log.info("applied migration %s", path.name)
