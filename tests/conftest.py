"""Tests run against real PostgreSQL and Redis, in a database and index of their own."""

import os
from urllib.parse import urlsplit

import httpx
import pytest

from certmesh import db, edge_sim
from certmesh.api import create_app
from certmesh.cache import Cache
from certmesh.config import Settings
from certmesh.services import Platform
from certmesh.worker import Worker

DATABASE = os.environ.get(
    "CERTMESH_TEST_DATABASE_URL", "postgresql://certmesh:certmesh@localhost:5432/certmesh_test")
REDIS = os.environ.get("CERTMESH_TEST_REDIS_URL", "redis://localhost:6379/15")


@pytest.fixture
def settings():
    # The fixture wipes its database, so refuse anything that is not plainly a test one.
    assert urlsplit(DATABASE).path.endswith("_test"), "Test database name must end in _test"
    return Settings(_env_file=None, database_url=DATABASE, redis_url=REDIS,
                    scheduler_enabled=False, retry_base_seconds=0.01, retry_cap_seconds=0.02,
                    job_max_attempts=4, worker_concurrency=8)


@pytest.fixture
async def platform(settings):
    pool, cache = await db.connect(settings, attempts=1), Cache(settings.redis_url)
    await pool.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    await cache.redis.flushdb()
    await db.migrate(pool)
    p = Platform(pool, cache, settings)
    await p.ensure_authority()
    yield p
    await cache.close()
    await pool.close()


@pytest.fixture
def edge(monkeypatch):
    """The simulator, called in-process with random faults turned off."""
    edge_sim.applied.clear()
    edge_sim.modes.clear()
    monkeypatch.setattr(edge_sim.settings, "edge_fault_rate", 0.0)
    monkeypatch.setattr(edge_sim.settings, "edge_latency_ms", 0)
    return edge_sim


@pytest.fixture
async def worker(platform, edge):
    w = Worker(platform, "test-worker")
    await w.edge.close()
    w.edge.http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=edge.app), base_url="http://edge")
    yield w
    await w.edge.close()


@pytest.fixture
async def client(platform, settings):
    app = create_app(settings)
    app.state.platform = platform
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
