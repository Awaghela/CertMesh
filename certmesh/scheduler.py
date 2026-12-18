"""Periodic work. Every worker runs a scheduler, but only the one holding the lock acts."""

import asyncio
import logging
import time

from . import queue
from .edge import EdgeClient, EdgeRejected, EdgeUnavailable
from .services import Platform

log = logging.getLogger("certmesh.scheduler")
LEADER_LOCK = 72_003


class Scheduler:
    def __init__(self, platform: Platform, edge: EdgeClient, worker_id: str):
        self.p, self.edge, self.worker_id = platform, edge, worker_id
        self._probed = self._purged = float("-inf")

    async def run(self) -> None:
        while True:
            try:
                # The lock belongs to this connection, so it frees itself if the process dies.
                async with self.p.pool.acquire() as conn:
                    if await conn.fetchval("SELECT pg_try_advisory_lock($1)", LEADER_LOCK):
                        log.info("%s is now the scheduler", self.worker_id)
                        try:
                            while True:
                                await conn.execute("SELECT 1")  # still connected, still leader
                                await self.tick()
                                await asyncio.sleep(self.p.settings.scheduler_interval_seconds)
                        finally:
                            await conn.execute("SELECT pg_advisory_unlock($1)", LEADER_LOCK)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduler round failed, will try again")
            await asyncio.sleep(self.p.settings.scheduler_interval_seconds)

    async def tick(self) -> None:
        recovered = await queue.recover(self.p.pool)
        if recovered:
            log.warning("recovered %s jobs from lost workers", recovered)
            await self.p.cache.wake(recovered)
        await self.queue_due_certificates()
        now = time.monotonic()
        if now - self._probed >= self.p.settings.probe_interval_seconds:
            self._probed = now
            await self.probe_nodes()
            await self.repair_drift()
        if now - self._purged >= 3600:
            self._purged = now
            await self.purge()

    async def queue_due_certificates(self) -> None:
        pool, s = self.p.pool, self.p.settings
        due = await pool.fetch(
            "SELECT id, hostname FROM certificates c WHERE next_check_at <= now()"
            " AND NOT EXISTS (SELECT 1 FROM jobs WHERE state IN ('queued','running')"
            "   AND dedupe_key = 'cert.validate:' || c.id)"
            " ORDER BY next_check_at LIMIT 2000"
        )
        renew = await pool.fetch(
            "SELECT id, hostname FROM certificates c WHERE auto_renew"
            " AND not_after <= now() + make_interval(days => $1)"
            # Wait an hour after a failed renewal rather than queueing it every few seconds.
            " AND NOT EXISTS (SELECT 1 FROM jobs WHERE dedupe_key = 'cert.renew:' || c.id"
            "   AND (state IN ('queued','running') OR (state = 'dead'"
            "        AND finished_at > now() - interval '1 hour')))"
            " ORDER BY not_after LIMIT 500", s.auto_renew_days,
        )
        jobs = [self.p.validate_job(r["id"], r["hostname"]) for r in due]
        jobs += [self.p.renew_job(r["id"], r["hostname"]) for r in renew]
        if jobs:
            await self.p.enqueue(jobs)

    async def probe_nodes(self) -> None:
        """Ask every node what it is running, and note any difference from our records."""
        gate = asyncio.Semaphore(24)
        nodes = await self.p.pool.fetch("SELECT id, mode, health FROM nodes ORDER BY id")

        async def probe(node) -> None:
            async with gate:
                for attempt in range(2):  # one failed probe is not enough to call a node down
                    try:
                        await self.edge.set_mode(node["id"], node["mode"])
                        state = await self.edge.state(node["id"])
                        health, error = "online", None
                        break
                    except (EdgeUnavailable, EdgeRejected) as exc:
                        state, health, error = None, "offline", str(exc)
                        if attempt == 0:
                            await asyncio.sleep(1)
                async with self.p.pool.acquire() as conn, conn.transaction():
                    await conn.execute(
                        "UPDATE nodes SET health = $2, last_error = $3, last_seen_at ="
                        " CASE WHEN $2 = 'online' THEN now() ELSE last_seen_at END WHERE id = $1",
                        node["id"], health, error,
                    )
                    if state is not None:
                        # A node running something older than we recorded has lost its state.
                        await conn.execute(
                            "UPDATE node_configs nc SET applied_version = r.version,"
                            " state = 'pending', updated_at = now()"
                            " FROM (SELECT x.config_id, COALESCE((($2::jsonb)"
                            "   -> x.config_id::text ->> 'version')::int, 0) AS version"
                            "   FROM node_configs x WHERE x.node_id = $1) r"
                            " WHERE nc.node_id = $1 AND nc.config_id = r.config_id"
                            # Rows touched a moment ago may be mid-sync; leave them alone.
                            " AND nc.applied_version > r.version"
                            " AND nc.updated_at < now() - interval '5 seconds'",
                            node["id"], state["configs"],
                        )
                    if health != node["health"] and node["health"] != "unknown":
                        await self.p.event(conn, "node.health", node["id"], f"Node went {health}")

        await asyncio.gather(*(probe(n) for n in nodes))

    async def repair_drift(self) -> None:
        """Queue a sync for any reachable node that is not on its desired version."""
        rows = await self.p.pool.fetch(
            "SELECT nc.node_id, nc.config_id, c.name FROM node_configs nc"
            " JOIN nodes n ON n.id = nc.node_id AND n.health = 'online'"
            " JOIN configs c ON c.id = nc.config_id WHERE nc.state <> 'synced'"
            " AND NOT EXISTS (SELECT 1 FROM jobs WHERE state IN ('queued','running')"
            "   AND dedupe_key = 'config.sync:' || nc.node_id || ':' || nc.config_id)"
        )
        if rows:
            await self.p.enqueue(
                [self.p.sync_job(r["node_id"], r["config_id"], r["name"]) for r in rows])

    async def purge(self) -> None:
        days = self.p.settings.job_retention_days
        await self.p.pool.execute(
            "DELETE FROM jobs WHERE state IN ('succeeded','superseded')"
            " AND finished_at < now() - make_interval(days => $1)", days)
        await self.p.pool.execute(
            "DELETE FROM events WHERE created_at < now() - make_interval(days => $1)", days * 4)
