import asyncio
from datetime import timedelta

from certmesh import pki, seed
from certmesh.cache import Cache
from certmesh.scheduler import Scheduler
from certmesh.services import Platform

SYNCED = "SELECT count(*) FROM node_configs WHERE state = 'synced'"


async def drain(worker):
    """Run the worker until the queue is empty."""
    task = asyncio.create_task(worker._claim_loop())
    async with asyncio.timeout(20):
        while await worker.p.pool.fetchval(
            "SELECT count(*) FROM jobs WHERE state IN ('queued','running')"
        ):
            await asyncio.sleep(0.02)
    worker.stop()
    await task
    worker.stopping.clear()


async def age(p):
    """Pretend the last sync was a while ago, so drift detection will look at it."""
    await p.pool.execute("UPDATE node_configs SET updated_at = now() - interval '1 minute'")


async def test_fleet_validation_matches_the_known_answers(platform, worker):
    items = seed.synthetic_certificates(await platform.signer(), 300)
    for item in items:
        item.auto_renew = False  # a renewal would change the answer
    await seed.load_certificates(platform, items)
    await Scheduler(platform, worker.edge, "s").queue_due_certificates()
    await drain(worker)
    actual = dict(await platform.pool.fetch("SELECT hostname, status FROM certificates"))
    assert actual == {i.hostname: i.expected for i in items}
    troubled = sum(i.expected != "valid" for i in items)
    assert troubled == await platform.pool.fetchval("SELECT count(*) FROM alerts")


async def test_renewal_replaces_the_certificate_and_closes_its_alert(platform, worker):
    soon = pki.issue(await platform.signer(), "a.example.com", days=3)
    cert_id = await platform.add_certificate("a.example.com", soon, "team", "production", True)
    assert await platform.pool.fetchval("SELECT level FROM alerts") == "critical"
    await Scheduler(platform, worker.edge, "s").queue_due_certificates()
    await drain(worker)
    row = await platform.pool.fetchrow("SELECT * FROM certificates WHERE id = $1", cert_id)
    assert (row["status"], row["generation"]) == ("valid", 2)
    assert row["not_after"] > pki.utcnow() + timedelta(days=80)
    old = await platform.pool.fetchrow("SELECT * FROM certificate_history")
    assert old["fingerprint"] == pki.describe(soon)["fingerprint"]
    open_alerts = "SELECT count(*) FROM alerts WHERE resolved_at IS NULL"
    assert await platform.pool.fetchval(open_alerts) == 0


async def test_publish_reaches_every_node_despite_failures(platform, worker, edge, monkeypatch):
    monkeypatch.setattr(edge.settings, "edge_fault_rate", 0.2)
    monkeypatch.setattr(platform.settings, "job_max_attempts", 30)
    await seed.load_nodes(platform, 40)
    config = await platform.create_config("tls", "", None, {"v": 1}, "")
    await platform.publish(config, {"v": 2}, "")
    await drain(worker)
    assert {edge.applied[n][config]["version"] for n in edge.applied} == {2}
    assert len(edge.applied) == 40
    assert await platform.pool.fetchval(SYNCED) == 40
    assert worker.retried > 0


async def test_region_limits_which_nodes_are_targeted(platform):
    await seed.load_nodes(platform, 10)
    await platform.create_config("eu", "", "eu-west-1", {}, "")
    assert await platform.pool.fetchval("SELECT count(*) FROM node_configs") == 2


async def test_offline_node_gives_up_then_catches_up_when_it_returns(platform, worker, edge):
    await seed.load_nodes(platform, 2)
    node = "us-east-1-edge-01"
    await platform.pool.execute("UPDATE nodes SET mode = 'offline' WHERE id = $1", node)
    edge.modes[node] = "offline"
    await platform.create_config("tls", "", None, {"v": 1}, "")
    await drain(worker)
    state = "SELECT state FROM node_configs WHERE node_id = $1"
    assert await platform.pool.fetchval(state, node) == "failed"
    scheduler = Scheduler(platform, worker.edge, "s")
    await scheduler.probe_nodes()
    await scheduler.repair_drift()  # still offline, so nothing should be queued
    assert await platform.pool.fetchval("SELECT count(*) FROM jobs WHERE state='queued'") == 0

    await platform.pool.execute("UPDATE nodes SET mode = 'healthy' WHERE id = $1", node)
    await scheduler.probe_nodes()
    await scheduler.repair_drift()
    await drain(worker)
    assert await platform.pool.fetchval(state, node) == "synced"


async def test_node_that_lost_its_state_is_repaired(platform, worker, edge):
    await seed.load_nodes(platform, 3)
    config = await platform.create_config("tls", "", None, {"v": 1}, "")
    await drain(worker)
    edge.applied.clear()
    await age(platform)
    scheduler = Scheduler(platform, worker.edge, "s")
    await scheduler.probe_nodes()
    await scheduler.repair_drift()
    await drain(worker)
    assert len(edge.applied) == 3
    assert all(n[config]["version"] == 1 for n in edge.applied.values())


async def test_everything_works_without_redis(platform, worker, settings):
    await platform.cache.close()
    offline = Platform(platform.pool, Cache("redis://127.0.0.1:1/0"), settings)
    worker.p = offline
    await seed.load_nodes(offline, 5)
    await offline.create_config("tls", "", None, {"v": 1}, "")
    await drain(worker)
    assert await offline.pool.fetchval(SYNCED) == 5


async def test_only_one_scheduler_leads(platform, worker, monkeypatch):
    ticks = []

    async def tick(self):
        ticks.append(self.worker_id)

    monkeypatch.setattr(Scheduler, "tick", tick)
    monkeypatch.setattr(platform.settings, "scheduler_interval_seconds", 0.02)
    a, b = (asyncio.create_task(Scheduler(platform, worker.edge, n).run()) for n in "ab")
    await asyncio.sleep(0.3)
    assert len(set(ticks)) == 1
    leader, other = (a, "b") if ticks[0] == "a" else (b, "a")
    leader.cancel()
    await asyncio.gather(leader, return_exceptions=True)
    await asyncio.sleep(0.3)
    assert ticks[-1] == other
    for task in (a, b):
        task.cancel()
    await asyncio.gather(a, b, return_exceptions=True)
