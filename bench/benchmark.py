"""End-to-end benchmark with failures injected on purpose.

Starts a real edge simulator, API and worker processes against real PostgreSQL and Redis, pushes
more than 10,000 operations through them, kills workers with SIGKILL along the way, then audits
every record. Exits non-zero if anything was lost, repeated or wrong.

    CERTMESH_BENCH_DATABASE_URL=postgresql://.../certmesh_bench python -m bench.benchmark

Inside the container image the same run is `python -m certmesh benchmark`. If no benchmark URLs
are given, it uses the app's own PostgreSQL server (database certmesh_bench, created if needed)
and Redis server (database 14), so it can run as a one-off ECS task next to a deployment.
"""

import argparse
import asyncio
import json
import os
import random
import re
import signal
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import httpx

from certmesh import db, seed
from certmesh.cache import Cache
from certmesh.config import Settings
from certmesh.services import Platform


def _beside(app_url: str | None, path: str, fallback: str) -> str:
    """The app's server with a different database, so benchmark data never mixes with real data."""
    if not app_url:
        return fallback
    return urlunsplit(urlsplit(app_url)._replace(path=path))


DATABASE = os.environ.get("CERTMESH_BENCH_DATABASE_URL") or _beside(
    os.environ.get("CERTMESH_DATABASE_URL"), "/certmesh_bench",
    "postgresql://certmesh:certmesh@localhost:5432/certmesh_bench")
REDIS = os.environ.get("CERTMESH_BENCH_REDIS_URL") or _beside(
    os.environ.get("CERTMESH_REDIS_URL"), "/14", "redis://localhost:6379/14")
# Where the run happened, as shown in the results. Set it when running somewhere else, like AWS.
MACHINE = os.environ.get("CERTMESH_BENCH_MACHINE") or (
    f"{os.cpu_count()} CPU cores, everything on one host")
MARKER = "BENCHMARK_RESULT_JSON "
EDGE_PORT, API_PORT = 9100, 8100
WAVES = 5
# Shipped with the app, so the dashboard can show the latest verified run.
OUT = Path(__file__).parents[1] / "certmesh" / "data" / "benchmark.json"


class Processes:
    def __init__(self, env: dict):
        self.env, self.workers, self.others = env, [], []

    def start(self, *args: str) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-m", "certmesh", *args], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def add_worker(self) -> None:
        self.workers.append(self.start("worker"))

    def kill_worker(self) -> None:
        victim = self.workers.pop(0)
        victim.send_signal(signal.SIGKILL)
        victim.wait()

    def stop(self) -> None:
        for process in self.workers + self.others:
            process.terminate()
        for process in self.workers + self.others:
            process.wait(30)


async def wait_until(check, limit: float = 600) -> None:
    async with asyncio.timeout(limit):
        while not await check():
            await asyncio.sleep(0.1)


async def ensure_database(url: str) -> None:
    """Create the benchmark database on first use. Needs a user allowed to create databases."""
    name = urlsplit(url).path.lstrip("/")
    assert re.fullmatch(r"[a-z0-9_]+_bench", name), "Benchmark database must end in _bench"
    try:
        await (await asyncpg.connect(url)).close()
    except asyncpg.InvalidCatalogNameError:
        admin = await asyncpg.connect(urlunsplit(urlsplit(url)._replace(path="/postgres")))
        try:
            await admin.execute(f'CREATE DATABASE "{name}"')
        finally:
            await admin.close()
        print(f"Created database {name}")


async def run(args) -> dict:
    await ensure_database(DATABASE)
    env = {
        "CERTMESH_DATABASE_URL": DATABASE, "CERTMESH_REDIS_URL": REDIS,
        "CERTMESH_EDGE_URL": f"http://127.0.0.1:{EDGE_PORT}",
        "CERTMESH_EDGE_FAULT_RATE": str(args.fault_rate), "CERTMESH_JOB_MAX_ATTEMPTS": "10",
        "CERTMESH_JOB_LEASE_SECONDS": "5", "CERTMESH_SCHEDULER_INTERVAL_SECONDS": "1",
        "CERTMESH_API_KEY": "", "CERTMESH_ENV": "development",
    }
    os.environ.update(env)
    settings = Settings(_env_file=None)
    pool, cache = await db.connect(settings), Cache(REDIS)
    await pool.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    await cache.redis.flushdb()
    await db.migrate(pool)
    p = Platform(pool, cache, settings)
    await p.ensure_authority()

    print(f"Preparing {args.certificates:,} certificates and {args.nodes} nodes")
    items = await asyncio.to_thread(
        seed.synthetic_certificates, await p.signer(), args.certificates)
    for item in items:
        item.auto_renew = False  # renewals are requested explicitly below
    await seed.load_certificates(p, items)
    await seed.load_nodes(p, args.nodes)
    # Keep the scheduler from queueing first checks, so the number of operations is exact.
    await pool.execute("UPDATE certificates SET next_check_at = now() + interval '1 day'")
    certs = await pool.fetch("SELECT id, hostname FROM certificates ORDER BY id")

    processes = Processes({**os.environ})
    kills = 0
    async with httpx.AsyncClient(timeout=10) as http:
        try:
            processes.others.append(processes.start("edge", "--port", str(EDGE_PORT)))
            processes.others.append(processes.start("api", "--port", str(API_PORT)))

            async def up(port):
                try:
                    return (await http.get(f"http://127.0.0.1:{port}/healthz")).is_success
                except httpx.HTTPError:
                    return False

            await wait_until(lambda: up(EDGE_PORT), 30)
            await wait_until(lambda: up(API_PORT), 30)

            async def finished():
                return not await pool.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM jobs WHERE state IN ('queued','running'))")

            async def succeeded():
                return await pool.fetchval("SELECT count(*) FROM jobs WHERE state='succeeded'")

            planned = 0
            for _ in range(args.workers):
                processes.add_worker()
            started = time.perf_counter()

            # 1. Check every certificate; lose a worker part-way.
            planned += await p.enqueue([p.validate_job(c["id"], c["hostname"]) for c in certs])

            async def half_checked():
                return await succeeded() >= len(certs) // 2

            await wait_until(half_checked)
            processes.kill_worker()
            kills += 1
            processes.add_worker()
            await wait_until(finished)
            validated = time.perf_counter() - started
            answers = {i.hostname: i.expected for i in items}
            rows = await pool.fetch("SELECT hostname, status FROM certificates")
            wrong = [r["hostname"] for r in rows if r["status"] != answers[r["hostname"]]]
            print(f"Checked {len(certs):,} certificates in {validated:.1f}s, {len(wrong)} wrong")

            # 2. Renew a share of the fleet while configuration rolls out in waves.
            renewals = random.Random(1).sample(list(certs), args.renewals)
            planned += await p.enqueue([p.renew_job(c["id"], c["hostname"]) for c in renewals])
            ids = {}
            for wave in range(1, WAVES + 1):
                for name, (description, region, content) in seed.CONFIGS.items():
                    body = content | {"wave": wave}
                    if name in ids:
                        await p.publish(ids[name], body, "")
                    else:
                        ids[name] = await p.create_config(name, description, region, body, "")
                    planned += await pool.fetchval(
                        "SELECT count(*) FROM node_configs WHERE config_id = $1", ids[name])
                if wave in (1, 3):
                    await asyncio.sleep(0.4)
                    processes.kill_worker()
                    kills += 1
                    processes.add_worker()

                async def converged():
                    return not await pool.fetchval(
                        "SELECT EXISTS (SELECT 1 FROM jobs WHERE kind = 'config.sync'"
                        " AND state IN ('queued','running'))")

                await wait_until(converged)
            await wait_until(finished)
            elapsed = time.perf_counter() - started
            print(f"Finished {planned:,} operations in {elapsed:.1f}s, {kills} workers killed")

            # 3. Audit. The edge is asked directly; our own records are not taken on trust.
            jobs = dict(await pool.fetch("SELECT state, count(*) FROM jobs GROUP BY 1"))
            stats = await pool.fetchrow(
                "SELECT sum(attempts - 1) AS retries, sum(recoveries) AS recoveries,"
                " count(*) FILTER (WHERE attempts > 1) AS needed_retry FROM jobs")
            expected = {
                r["id"]: await pool.fetchval(
                    "SELECT checksum FROM config_versions WHERE config_id=$1 AND version=$2",
                    r["id"], r["current_version"])
                for r in await pool.fetch("SELECT id, current_version FROM configs")}
            targets = await pool.fetch("SELECT node_id, config_id FROM node_configs")
            mismatched = 0
            edge = f"http://127.0.0.1:{EDGE_PORT}"
            for node in {t["node_id"] for t in targets}:
                running = (await http.get(f"{edge}/nodes/{node}")).json()["configs"]
                for t in targets:
                    if t["node_id"] == node:
                        got = running.get(str(t["config_id"]), {}).get("checksum")
                        mismatched += got != expected[t["config_id"]]
            renewed_once = await pool.fetchval(
                "SELECT count(*) FROM certificates c WHERE generation = 2 AND status = 'valid'"
                " AND 1 = (SELECT count(*) FROM certificate_history h"
                "          WHERE h.certificate_id = c.id)")
            touched = await pool.fetchval(
                "SELECT count(*) FROM certificates WHERE generation > 1")

            reads = await read_latency(http, certs)
        finally:
            processes.stop()
            await cache.close()
            await pool.close()

    checks = {
        "every operation finished successfully": jobs == {"succeeded": planned},
        "every certificate got the correct status": not wrong,
        "every requested renewal happened exactly once":
            renewed_once == touched == args.renewals,
        "every node runs the latest configuration": mismatched == 0,
        "at least 5,000 certificates": len(certs) >= 5000,
        "at least 10,000 operations": planned >= 10000,
    }
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": MACHINE,
        "certificates": len(certs), "nodes": args.nodes, "workers": args.workers,
        "operations": planned,
        "breakdown": {"certificate checks": len(certs), "renewals": args.renewals,
                      "configuration syncs": planned - len(certs) - args.renewals},
        "seconds": round(elapsed, 1), "operations_per_second": round(planned / elapsed),
        "checks_per_second": round(len(certs) / validated),
        "injected_edge_failure_rate": args.fault_rate, "workers_killed": kills,
        "retries": stats["retries"], "operations_needing_retry": stats["needed_retry"],
        "jobs_recovered_from_killed_workers": stats["recoveries"],
        "config_targets_verified": len(targets), "api_reads": reads,
        "job_states": jobs, "checks": checks, "passed": all(checks.values()),
    }


async def read_latency(http: httpx.AsyncClient, certs, total: int = 4000) -> dict:
    """Certificate detail reads over HTTP, 20 at a time, spread over 500 popular certificates."""
    rng = random.Random(2)
    popular = [c["id"] for c in rng.sample(list(certs), 500)]
    before = (await http.get(f"http://127.0.0.1:{API_PORT}/api/overview")).json()["cache"]
    times: list[float] = []
    queue = iter([rng.choice(popular) for _ in range(total)])

    async def reader():
        for cert_id in queue:
            begin = time.perf_counter()
            response = await http.get(f"http://127.0.0.1:{API_PORT}/api/certificates/{cert_id}")
            response.raise_for_status()
            times.append((time.perf_counter() - begin) * 1000)

    begin = time.perf_counter()
    await asyncio.gather(*(reader() for _ in range(20)))
    seconds = time.perf_counter() - begin
    after = (await http.get(f"http://127.0.0.1:{API_PORT}/api/overview")).json()["cache"]
    hits, misses = after["hits"] - before["hits"], after["misses"] - before["misses"]
    cuts = statistics.quantiles(times, n=100)
    return {"requests": total, "per_second": round(total / seconds), "p50_ms": round(cuts[49], 1),
            "p95_ms": round(cuts[94], 1), "cache_hit_rate": round(hits / (hits + misses), 3)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--certificates", type=int, default=5200)
    parser.add_argument("--nodes", type=int, default=200)
    parser.add_argument("--renewals", type=int, default=2000)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--fault-rate", type=float, default=0.08)
    result = asyncio.run(run(parser.parse_args()))
    for name, ok in result["checks"].items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    # One line that scripts can pick out of the logs, for runs inside a container.
    print(MARKER + json.dumps(result, separators=(",", ":")), flush=True)
    try:
        OUT.write_text(json.dumps(result, indent=2) + "\n")
        print(f"Details written to {OUT}")
    except OSError:
        print("Read-only file system: copy the result line above to keep it")
    sys.exit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
