import asyncio
from collections import Counter

import pytest

from certmesh import queue
from certmesh.queue import NewJob


def jobs(n, kind="cert.validate"):
    return [NewJob(kind, str(i), {"certificate_id": i}, f"host-{i}") for i in range(n)]


async def states(p):
    return dict(await p.pool.fetch("SELECT state, count(*) FROM jobs GROUP BY 1"))


async def test_every_job_is_claimed_exactly_once(platform):
    await platform.enqueue(jobs(300))
    seen = []

    async def claimer(name):
        while got := await queue.claim(platform.pool, name, 7, 30):
            seen.extend(j.id for j in got)

    await asyncio.gather(*(claimer(f"w{i}") for i in range(8)))
    assert len(seen) == 300
    assert max(Counter(seen).values()) == 1


async def test_waiting_jobs_are_not_duplicated_but_running_ones_do_not_block(platform):
    await platform.enqueue(jobs(1))
    await platform.enqueue(jobs(1))
    assert await states(platform) == {"queued": 1}
    await queue.claim(platform.pool, "w", 1, 30)
    await platform.enqueue(jobs(1))
    assert await states(platform) == {"queued": 1, "running": 1}


async def test_lost_worker_is_recovered_and_its_late_result_discarded(platform):
    await platform.enqueue(jobs(1))
    [job] = await queue.claim(platform.pool, "dead", 1, 0)
    await asyncio.sleep(0.01)
    assert await queue.recover(platform.pool) == 1
    [again] = await queue.claim(platform.pool, "alive", 1, 30)
    assert (again.id, again.attempts) == (job.id, 2)
    async with platform.pool.acquire() as conn:
        with pytest.raises(queue.LeaseLost):
            await queue.complete(conn, job, "dead")
        await queue.complete(conn, again, "alive")


async def test_same_worker_reclaiming_still_fences_the_first_attempt(platform):
    await platform.enqueue(jobs(1))
    [first] = await queue.claim(platform.pool, "w", 1, 0)
    await asyncio.sleep(0.01)
    await queue.recover(platform.pool)
    await queue.claim(platform.pool, "w", 1, 30)
    async with platform.pool.acquire() as conn:
        with pytest.raises(queue.LeaseLost):
            await queue.complete(conn, first, "w")


async def test_recovery_stops_at_the_attempt_limit(platform):
    await platform.enqueue(jobs(1))
    for _ in range(platform.settings.job_max_attempts):
        assert await queue.claim(platform.pool, "crashy", 1, 0)
        await asyncio.sleep(0.01)
        await queue.recover(platform.pool)
    assert await states(platform) == {"dead": 1}


async def test_retry_gives_way_to_newer_work(platform):
    await platform.enqueue(jobs(1))
    [job] = await queue.claim(platform.pool, "w", 1, 30)
    await platform.enqueue(jobs(1))
    async with platform.pool.acquire() as conn:
        assert await queue.fail(conn, job, "w", "boom", 1) == "superseded"
    assert await states(platform) == {"queued": 1, "superseded": 1}


async def test_two_lost_jobs_for_one_subject_recover_into_one(platform):
    for worker in ("a", "b"):
        await platform.enqueue(jobs(1))
        await queue.claim(platform.pool, worker, 1, 0)
    await asyncio.sleep(0.01)
    assert await queue.recover(platform.pool) == 2
    assert await states(platform) == {"queued": 1, "superseded": 1}


def test_backoff_grows_and_is_capped():
    for attempt in range(1, 12):
        ceiling = min(60, 0.5 * 2 ** (attempt - 1))
        assert ceiling / 2 <= queue.backoff(attempt, 0.5, 60) <= ceiling
