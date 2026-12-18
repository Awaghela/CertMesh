"""Worker process: claims jobs, runs many at once, and survives losing any dependency."""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
import uuid

import asyncpg

from . import queue
from .edge import EdgeClient
from .handlers import GAVE_UP, HANDLERS, Permanent
from .scheduler import Scheduler
from .services import Platform

log = logging.getLogger("certmesh.worker")
DB_ERRORS = (asyncpg.PostgresConnectionError, asyncpg.InterfaceError, OSError, TimeoutError)


class Worker:
    def __init__(self, platform: Platform, worker_id: str | None = None):
        self.p = platform
        self.s = platform.settings
        self.id = worker_id or f"{socket.gethostname()[:20]}-{os.getpid()}-{uuid.uuid4().hex[:4]}"
        self.edge = EdgeClient(self.s.edge_url, self.s.edge_timeout_seconds)
        self.running: dict[int, asyncio.Task] = {}
        self.done = self.retried = 0
        self.started = time.time()
        self.stopping = asyncio.Event()
        self._freed = asyncio.Event()

    async def run(self) -> None:
        log.info("worker %s started, %s slots", self.id, self.s.worker_concurrency)
        background = [asyncio.create_task(self._heartbeat())]
        if self.s.scheduler_enabled:
            background.append(asyncio.create_task(Scheduler(self.p, self.edge, self.id).run()))
        try:
            await self._claim_loop()
        finally:
            await self._drain()
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            await self.p.cache.forget_worker(self.id)
            await self.edge.close()
            log.info("worker %s stopped after %s jobs", self.id, self.done)

    def stop(self) -> None:
        self.stopping.set()
        self._freed.set()

    async def _claim_loop(self) -> None:
        while not self.stopping.is_set():
            free = self.s.worker_concurrency - len(self.running)
            if free == 0:
                self._freed.clear()
                await self._freed.wait()
                continue
            try:
                jobs = await queue.claim(self.p.pool, self.id, free, self.s.job_lease_seconds)
            except DB_ERRORS as exc:
                log.warning("database unavailable, retrying: %s", exc)
                await self._pause(1)
                continue
            for job in jobs:
                task = asyncio.create_task(self._execute(job))
                self.running[job.id] = task
                task.add_done_callback(lambda _, job_id=job.id: self._finished(job_id))
            if not jobs:
                await self._idle()

    def _finished(self, job_id: int) -> None:
        self.running.pop(job_id, None)
        self._freed.set()

    async def _pause(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.stopping.wait(), seconds)

    async def _idle(self) -> None:
        """Wait for a nudge from Redis, but never longer than a second: retries come due too."""
        if not await self.p.cache.wait_for_wake(1):
            await self._pause(0.5)

    async def _execute(self, job: queue.Job) -> None:
        try:
            try:
                # The lease is renewed while a job runs, so cap how long one can take.
                async with asyncio.timeout(self.s.job_lease_seconds * 2):
                    outcome = await HANDLERS[job.kind](self.p, self.edge, job)
                async with self.p.pool.acquire() as conn, conn.transaction():
                    await queue.complete(conn, job, self.id)
                    if outcome.commit:
                        await outcome.commit(conn)
                self.done += 1
                await self.p.cache.drop(*outcome.drop)
            except (queue.LeaseLost, asyncio.CancelledError):
                raise
            except Exception as exc:
                await self._failed(job, exc)
        except queue.LeaseLost:
            log.warning("job %s was taken over by another worker, result discarded", job.id)
        except DB_ERRORS as exc:
            # The lease will run out and the job will be picked up again.
            log.warning("could not record job %s: %s", job.id, exc)

    async def _failed(self, job: queue.Job, exc: Exception) -> None:
        error = (str(exc) or type(exc).__name__)[:500]
        final = isinstance(exc, Permanent) or job.attempts >= job.max_attempts
        delay = None if final else queue.backoff(
            job.attempts, self.s.retry_base_seconds, self.s.retry_cap_seconds
        )
        async with self.p.pool.acquire() as conn, conn.transaction():
            state = await queue.fail(conn, job, self.id, error, delay)
            if state == "dead":
                if job.kind in GAVE_UP:
                    await GAVE_UP[job.kind](conn, job, error)
                await self.p.event(conn, "job.failed", job.subject,
                                   f"Gave up after {job.attempts} attempts: {error}")
        self.retried += state == "queued"
        log.info("job %s (%s) attempt %s failed: %s", job.id, job.kind, job.attempts, error)

    async def _heartbeat(self) -> None:
        """Extend leases and report status."""
        while True:
            with contextlib.suppress(*DB_ERRORS):
                if self.running:
                    await queue.extend(self.p.pool, self.id, list(self.running),
                                       self.s.job_lease_seconds)
            await self.p.cache.heartbeat(self.id, {
                "id": self.id, "busy": len(self.running), "slots": self.s.worker_concurrency,
                "done": self.done, "retried": self.retried, "started": self.started,
            })
            await asyncio.sleep(min(2, self.s.job_lease_seconds / 3))

    async def _drain(self) -> None:
        """Finish what is running, then hand back whatever is left."""
        if self.running:
            _, late = await asyncio.wait(
                list(self.running.values()), timeout=self.s.shutdown_grace_seconds)
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)
        with contextlib.suppress(*DB_ERRORS):
            await queue.release(self.p.pool, self.id)


async def main(platform: Platform) -> None:
    worker = Worker(platform)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.stop)
    await worker.run()
