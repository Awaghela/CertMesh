"""Durable job queue on PostgreSQL.

Guarantees
  * A job is claimed by one worker at a time (FOR UPDATE SKIP LOCKED plus a lease).
  * A job held by a dead worker becomes claimable when its lease runs out.
  * Results are written in the same transaction that closes the job, and only if the
    worker still owns the lease. Delivery is at least once; database effects happen once.
"""

import random
from dataclasses import dataclass

import asyncpg

# Lower runs first.
PRIORITY = {"config.sync": 1, "cert.renew": 3, "cert.validate": 5}


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    payload: dict
    subject: str
    attempts: int
    max_attempts: int

    @classmethod
    def from_row(cls, row) -> "Job":
        return cls(
            row["id"], row["kind"], row["payload"], row["subject"],
            row["attempts"], row["max_attempts"],
        )


@dataclass(frozen=True)
class NewJob:
    kind: str
    key: str
    payload: dict
    subject: str


class LeaseLost(Exception):
    """Another worker took the job over; this result must be discarded."""


def backoff(attempt: int, base: float, cap: float) -> float:
    """Exponential backoff with jitter, so a recovering node is not hit all at once."""
    ceiling = min(cap, base * 2 ** (attempt - 1))
    return random.uniform(ceiling / 2, ceiling)


async def enqueue(conn: asyncpg.Connection, jobs: list[NewJob], max_attempts: int) -> int:
    """Queue jobs. If one is already waiting for the same key, it is brought forward instead."""
    if not jobs:
        return 0
    unique = {j.kind + ":" + j.key: j for j in jobs}
    keys = sorted(unique)  # consistent lock order between concurrent callers
    ordered = [unique[k] for k in keys]
    rows = await conn.fetch(
        """
        INSERT INTO jobs (kind, payload, dedupe_key, subject, priority, max_attempts)
        SELECT * FROM unnest($1::text[], $2::jsonb[], $3::text[], $4::text[], $5::smallint[],
                             $6::int[])
        ON CONFLICT (dedupe_key) WHERE state = 'queued'
        DO UPDATE SET run_at = LEAST(jobs.run_at, EXCLUDED.run_at)
        RETURNING id
        """,
        [j.kind for j in ordered],
        [j.payload for j in ordered],
        keys,
        [j.subject for j in ordered],
        [PRIORITY[j.kind] for j in ordered],
        [max_attempts] * len(ordered),
    )
    return len(rows)


async def claim(pool: asyncpg.Pool, worker_id: str, limit: int, lease: float) -> list[Job]:
    rows = await pool.fetch(
        """
        WITH next AS (
            SELECT id FROM jobs
            WHERE state = 'queued' AND run_at <= now()
            ORDER BY priority, run_at, id
            FOR UPDATE SKIP LOCKED
            LIMIT $2
        )
        UPDATE jobs SET state = 'running', attempts = attempts + 1, leased_by = $1,
                        leased_until = now() + make_interval(secs => $3)
        FROM next WHERE jobs.id = next.id
        RETURNING jobs.*
        """,
        worker_id, limit, lease,
    )
    return [Job.from_row(r) for r in rows]


async def extend(pool: asyncpg.Pool, worker_id: str, ids: list[int], lease: float) -> None:
    await pool.execute(
        "UPDATE jobs SET leased_until = now() + make_interval(secs => $3)"
        " WHERE id = ANY($2::bigint[]) AND state = 'running' AND leased_by = $1",
        worker_id, ids, lease,
    )


async def complete(conn: asyncpg.Connection, job: Job, worker_id: str) -> None:
    """Close the job. Call first inside the transaction that writes its results."""
    row = await conn.fetchrow(
        "UPDATE jobs SET state = 'succeeded', finished_at = now(), leased_by = NULL,"
        " leased_until = NULL, last_error = NULL"
        " WHERE id = $1 AND state = 'running' AND leased_by = $2 AND attempts = $3 RETURNING id",
        job.id, worker_id, job.attempts,
    )
    if row is None:
        raise LeaseLost(job.id)


async def fail(
    conn: asyncpg.Connection, job: Job, worker_id: str, error: str, delay: float | None
) -> str:
    """Schedule a retry after `delay` seconds, or give up when `delay` is None."""
    owned = "id = $1 AND state = 'running' AND leased_by = $2 AND attempts = $3"
    if delay is None:
        done = await conn.execute(
            "UPDATE jobs SET state = 'dead', finished_at = now(), leased_by = NULL,"
            f" leased_until = NULL, last_error = $4 WHERE {owned}",
            job.id, worker_id, job.attempts, error,
        )
        state = "dead"
    else:
        try:
            async with conn.transaction():
                done = await conn.execute(
                    "UPDATE jobs SET state = 'queued', leased_by = NULL, leased_until = NULL,"
                    f" last_error = $4, run_at = now() + make_interval(secs => $5) WHERE {owned}",
                    job.id, worker_id, job.attempts, error, delay,
                )
            state = "queued"
        except asyncpg.UniqueViolationError:
            # Newer work for the same subject is already waiting and will cover this one.
            done = await _supersede(conn, job.id, error)
            state = "superseded"
    if done == "UPDATE 0":
        raise LeaseLost(job.id)
    return state


async def _supersede(conn: asyncpg.Connection, job_id: int, error: str | None) -> str:
    return await conn.execute(
        "UPDATE jobs SET state = 'superseded', finished_at = now(), leased_by = NULL,"
        " leased_until = NULL, last_error = $2 WHERE id = $1 AND state = 'running'",
        job_id, error,
    )


async def release(pool: asyncpg.Pool, worker_id: str) -> int:
    """Hand back everything this worker still holds (used during shutdown)."""
    return await _requeue(pool, "leased_by = $1", worker_id)


async def recover(pool: asyncpg.Pool) -> int:
    """Requeue jobs whose worker vanished."""
    return await _requeue(pool, "leased_until < now() AND $1::text IS NULL", None)


async def _requeue(pool: asyncpg.Pool, where: str, arg: str | None) -> int:
    count = 0
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            f"SELECT id, attempts, max_attempts FROM jobs WHERE state = 'running' AND {where}"
            " ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1000",
            arg,
        )
        for row in rows:
            error = "Worker stopped before finishing this job"
            if row["attempts"] >= row["max_attempts"]:
                await conn.execute(
                    "UPDATE jobs SET state = 'dead', finished_at = now(), leased_by = NULL,"
                    " leased_until = NULL, last_error = $2, recoveries = recoveries + 1"
                    " WHERE id = $1",
                    row["id"], error,
                )
            else:
                try:
                    async with conn.transaction():
                        await conn.execute(
                            "UPDATE jobs SET state = 'queued', run_at = now(), leased_by = NULL,"
                            " leased_until = NULL, last_error = $2, recoveries = recoveries + 1"
                            " WHERE id = $1",
                            row["id"], error,
                        )
                except asyncpg.UniqueViolationError:
                    await _supersede(conn, row["id"], error)
            count += 1
    return count
