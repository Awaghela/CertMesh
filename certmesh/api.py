"""HTTP API and dashboard."""

import hmac
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import __version__, db, metrics, pki
from .cache import Cache
from .config import Settings, get_settings
from .queue import NewJob
from .services import Conflict, NotFound, Platform

STATIC = Path(__file__).parent / "static"
STATUSES = ("valid", "expiring", "critical", "expired", "invalid", "pending")
Status = Literal["valid", "expiring", "critical", "expired", "invalid", "pending"]
JobState = Literal["queued", "running", "succeeded", "dead", "superseded"]
JobKind = Literal["cert.validate", "cert.renew", "config.sync"]
SORTS = {
    "expiry": "not_after ASC, id ASC",
    "-expiry": "not_after DESC, id DESC",
    "hostname": "hostname ASC",
    "-hostname": "hostname DESC",
    "checked": "last_checked_at ASC NULLS FIRST, id ASC",
    "-checked": "last_checked_at DESC NULLS LAST, id DESC",
}


def platform(request: Request) -> Platform:
    return request.app.state.platform


P = Annotated[Platform, Depends(platform)]


def require_key(request: Request, x_api_key: Annotated[str, Header()] = "") -> None:
    expected = request.app.state.platform.settings.api_key
    if expected and not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(401, "Enter a valid access key")


api = APIRouter(prefix="/api", dependencies=[Depends(require_key)])


# Request bodies ------------------------------------------------------------------


class Owned(BaseModel):
    hostname: str = Field(max_length=253)
    owner: str = Field("platform", min_length=1, max_length=60)
    environment: Literal["production", "staging", "development"] = "production"
    auto_renew: bool = False

    @field_validator("hostname")
    @classmethod
    def _hostname(cls, value: str) -> str:
        return pki.normalize_hostname(value)


class Issue(Owned):
    days: int = Field(90, ge=1, le=397)
    auto_renew: bool = True


class Import(Owned):
    pem: str = Field(max_length=32_000)


class CertificatePatch(BaseModel):
    auto_renew: bool


class Publish(BaseModel):
    content: dict
    note: str = Field("", max_length=200)
    expected_version: int | None = None


class NewConfig(BaseModel):
    name: str = Field(min_length=2, max_length=60, pattern=r"^[a-z0-9][a-z0-9-]*$")
    description: str = Field("", max_length=200)
    region: str | None = None
    content: dict
    note: str = Field("First version", max_length=200)


class Rollback(BaseModel):
    version: int = Field(ge=1)


class NodeMode(BaseModel):
    mode: Literal["healthy", "flaky", "offline"]


# Overview ------------------------------------------------------------------------


@api.get("/session")
async def session(p: P) -> dict:
    return {"version": __version__, "environment": p.settings.env}


@api.get("/overview")
async def overview(p: P) -> dict:
    async def load():
        async with p.pool.acquire() as c:
            certs = dict(await c.fetch("SELECT status, count(*) FROM certificates GROUP BY 1"))
            nodes = dict(await c.fetch("SELECT health, count(*) FROM nodes GROUP BY 1"))
            sync = dict(await c.fetch("SELECT state, count(*) FROM node_configs GROUP BY 1"))
            jobs = await c.fetchrow(
                "SELECT count(*) FILTER (WHERE state='queued') AS queued,"
                " count(*) FILTER (WHERE state='running') AS running,"
                " count(*) FILTER (WHERE state='dead') AS dead"
                " FROM jobs WHERE state IN ('queued','running','dead')")
            alerts = await c.fetchrow(
                "SELECT count(*) AS open, count(*) FILTER (WHERE acknowledged_at IS NULL)"
                " AS unacknowledged FROM alerts WHERE resolved_at IS NULL")
            renewing = await c.fetchval(
                "SELECT count(*) FROM certificates WHERE auto_renew AND status IN"
                " ('expiring','critical')")
        return {
            "certificates": {s: certs.get(s, 0) for s in STATUSES} | {"total": sum(certs.values())},
            "renewing": renewing,
            "nodes": {s: nodes.get(s, 0) for s in ("online", "offline", "unknown")},
            "sync": {s: sync.get(s, 0) for s in ("synced", "pending", "failed")},
            "jobs": dict(jobs),
            "alerts": dict(alerts),
        }

    data = await p.cache.get_or_load("overview", p.settings.overview_ttl_seconds, load)
    return data | {"cache": await p.cache.stats(), "workers": len(await p.cache.workers())}


@api.get("/horizon")
async def horizon(p: P) -> dict:
    """Every certificate as [id, days to expiry, status index, hostname], for the timeline."""
    async def load():
        rows = await p.pool.fetch(
            "SELECT id, hostname, status, extract(epoch FROM not_after - now()) / 86400 AS days"
            " FROM certificates ORDER BY not_after, id LIMIT 20000")
        return {
            "statuses": STATUSES,
            "points": [[r["id"], round(float(r["days"]), 2), STATUSES.index(r["status"]),
                        r["hostname"]] for r in rows],
        }

    return await p.cache.get_or_load("horizon", 5, load)


@api.get("/throughput")
async def throughput(p: P) -> list[dict]:
    """Finished jobs per minute over the last hour."""
    async def load():
        rows = await p.pool.fetch(
            "SELECT m AS minute, count(j.id) FILTER (WHERE kind='cert.validate') AS validated,"
            " count(j.id) FILTER (WHERE kind='cert.renew') AS renewed,"
            " count(j.id) FILTER (WHERE kind='config.sync') AS synced,"
            " COALESCE(sum(j.attempts - 1), 0) AS retries"
            " FROM generate_series(date_trunc('minute', now()) - interval '59 minutes',"
            "   date_trunc('minute', now()), interval '1 minute') m"
            " LEFT JOIN jobs j ON j.finished_at >= m AND j.finished_at < m + interval '1 minute'"
            "   AND j.state = 'succeeded' GROUP BY m ORDER BY m")
        return [dict(r) | {"minute": r["minute"].isoformat()} for r in rows]

    return await p.cache.get_or_load("throughput", 5, load)


@api.get("/events")
async def events(p: P, limit: Annotated[int, Query(ge=1, le=200)] = 30,
                 subject: str | None = None) -> list[dict]:
    rows = await p.pool.fetch(
        "SELECT * FROM events WHERE $2::text IS NULL OR subject = $2 ORDER BY id DESC LIMIT $1",
        limit, subject)
    return [dict(r) for r in rows]


@api.get("/metrics")
async def live_metrics(p: P, request: Request) -> dict:
    """Live numbers for the Metrics page, plus the latest verified benchmark."""
    snap = await p.cache.get_or_load("metrics", 5, lambda: metrics.snapshot(p))
    cache = await p.cache.stats()
    return {
        "live": snap | {"cache": cache, "workers": len(await p.cache.workers()),
                        "api": request.app.state.requests.summary()},
        "benchmark": metrics.benchmark(),
    }


# Alerts --------------------------------------------------------------------------


@api.get("/alerts")
async def alerts(p: P, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[dict]:
    rows = await p.pool.fetch(
        "SELECT a.*, c.hostname, c.owner, c.status, c.not_after FROM alerts a"
        " JOIN certificates c ON c.id = a.certificate_id WHERE a.resolved_at IS NULL"
        " AND a.acknowledged_at IS NULL"
        " ORDER BY (a.level = 'critical') DESC, (c.status = 'critical') DESC,"
        " a.opened_at DESC, a.id LIMIT $1", limit)
    return [dict(r) for r in rows]


@api.post("/alerts/{alert_id}/acknowledge")
async def acknowledge(p: P, alert_id: int) -> dict:
    done = await p.pool.fetchval(
        "UPDATE alerts SET acknowledged_at = COALESCE(acknowledged_at, now())"
        " WHERE id = $1 RETURNING id", alert_id)
    if done is None:
        raise NotFound("That alert does not exist")
    await p.cache.drop("overview")
    return {"ok": True}


# Certificates --------------------------------------------------------------------


@api.get("/certificates")
async def certificates(
    p: P,
    status: Status | None = None,
    search: Annotated[str, Query(max_length=253)] = "",
    sort: Literal["expiry", "-expiry", "hostname", "-hostname", "checked", "-checked"] = "expiry",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict:
    escaped = search.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    where = ("($1::text IS NULL OR status = $1)"
             " AND (hostname LIKE '%' || $2 || '%' OR owner LIKE '%' || $2 || '%')")
    total = await p.pool.fetchval(
        f"SELECT count(*) FROM certificates WHERE {where}", status, escaped)
    rows = await p.pool.fetch(
        "SELECT id, hostname, owner, environment, issuer, key_algorithm, status, not_before,"
        " not_after, auto_renew, generation, last_checked_at, fingerprint FROM certificates"
        f" WHERE {where} ORDER BY {SORTS[sort]} LIMIT $3 OFFSET $4",
        status, escaped, size, (page - 1) * size)
    return {"total": total, "page": page, "size": size, "items": [dict(r) for r in rows]}


async def _certificate(p: Platform, cert_id: int) -> dict:
    async def load():
        row = await p.pool.fetchrow("SELECT * FROM certificates WHERE id = $1", cert_id)
        if row is None:
            return None
        history = await p.pool.fetch(
            "SELECT generation, fingerprint, not_before, not_after, replaced_at"
            " FROM certificate_history WHERE certificate_id = $1 ORDER BY generation DESC LIMIT 20",
            cert_id)
        data = {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()}
        data["names"] = pki.names(pki.parse(row["pem"]))
        data["history"] = [
            {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in h.items()}
            for h in history]
        return data

    data = await p.cache.get_or_load(f"cert:{cert_id}", p.settings.cache_ttl_seconds, load)
    if data is None:
        raise NotFound("That certificate does not exist")
    return data


@api.get("/certificates/{cert_id}")
async def certificate(p: P, cert_id: int) -> dict:
    return await _certificate(p, cert_id)


@api.post("/certificates/issue", status_code=201)
async def issue(p: P, body: Issue) -> dict:
    cert = pki.issue(await p.signer(), body.hostname, days=body.days)
    cert_id = await p.add_certificate(body.hostname, cert, body.owner, body.environment,
                                      body.auto_renew)
    return await _certificate(p, cert_id)


@api.post("/certificates/import", status_code=201)
async def import_certificate(p: P, body: Import) -> dict:
    cert_id = await p.add_certificate(body.hostname, pki.parse(body.pem), body.owner,
                                      body.environment, body.auto_renew)
    return await _certificate(p, cert_id)


@api.post("/certificates/validate-all", status_code=202)
async def validate_all(p: P) -> dict:
    rows = await p.pool.fetch("SELECT id, hostname FROM certificates ORDER BY id")
    return {"queued": await p.enqueue([p.validate_job(r["id"], r["hostname"]) for r in rows])}


@api.post("/certificates/{cert_id}/validate", status_code=202)
async def validate(p: P, cert_id: int) -> dict:
    cert = await _certificate(p, cert_id)
    return {"queued": await p.enqueue([p.validate_job(cert_id, cert["hostname"])])}


@api.post("/certificates/{cert_id}/renew", status_code=202)
async def renew(p: P, cert_id: int) -> dict:
    cert = await _certificate(p, cert_id)
    return {"queued": await p.enqueue([p.renew_job(cert_id, cert["hostname"])])}


@api.patch("/certificates/{cert_id}")
async def patch_certificate(p: P, cert_id: int, body: CertificatePatch) -> dict:
    await p.pool.execute("UPDATE certificates SET auto_renew=$2, updated_at=now() WHERE id=$1",
                         cert_id, body.auto_renew)
    await p.cache.drop(f"cert:{cert_id}")
    return await _certificate(p, cert_id)


@api.delete("/certificates/{cert_id}", status_code=204)
async def delete_certificate(p: P, cert_id: int) -> None:
    async with p.pool.acquire() as conn, conn.transaction():
        hostname = await conn.fetchval(
            "DELETE FROM certificates WHERE id = $1 RETURNING hostname", cert_id)
        if hostname is None:
            raise NotFound("That certificate does not exist")
        await p.event(conn, "certificate.removed", hostname, "Stopped tracking")
    await p.cache.drop(f"cert:{cert_id}", "overview", "horizon")


# Configurations ------------------------------------------------------------------


@api.get("/configs")
async def configs(p: P) -> list[dict]:
    rows = await p.pool.fetch(
        "SELECT c.*, count(nc.node_id) AS nodes,"
        " count(*) FILTER (WHERE nc.state = 'synced') AS synced,"
        " count(*) FILTER (WHERE nc.state = 'failed') AS failed"
        " FROM configs c LEFT JOIN node_configs nc ON nc.config_id = c.id"
        " GROUP BY c.id ORDER BY c.name")
    return [dict(r) for r in rows]


@api.post("/configs", status_code=201)
async def create_config(p: P, body: NewConfig) -> dict:
    return {"id": await p.create_config(body.name, body.description, body.region, body.content,
                                        body.note)}


@api.get("/configs/{config_id}")
async def config(p: P, config_id: int) -> dict:
    row = await p.pool.fetchrow("SELECT * FROM configs WHERE id = $1", config_id)
    if row is None:
        raise NotFound("That configuration does not exist")
    versions = await p.pool.fetch(
        "SELECT version, content, checksum, note, created_at FROM config_versions"
        " WHERE config_id = $1 ORDER BY version DESC LIMIT 50", config_id)
    nodes = await p.pool.fetch(
        "SELECT nc.node_id, n.region, n.health, nc.applied_version, nc.desired_version, nc.state,"
        " nc.last_error FROM node_configs nc JOIN nodes n ON n.id = nc.node_id"
        " WHERE nc.config_id = $1 ORDER BY n.region, nc.node_id", config_id)
    return dict(row) | {"versions": [dict(v) for v in versions], "nodes": [dict(n) for n in nodes]}


@api.post("/configs/{config_id}/versions", status_code=201)
async def publish(p: P, config_id: int, body: Publish) -> dict:
    return {"version": await p.publish(config_id, body.content, body.note, body.expected_version)}


@api.post("/configs/{config_id}/rollback", status_code=201)
async def rollback(p: P, config_id: int, body: Rollback) -> dict:
    return {"version": await p.rollback(config_id, body.version)}


# Edge nodes ----------------------------------------------------------------------


@api.get("/nodes")
async def nodes(p: P) -> list[dict]:
    rows = await p.pool.fetch(
        "SELECT n.*, count(nc.config_id) AS configs,"
        " count(*) FILTER (WHERE nc.state = 'synced') AS synced,"
        " count(*) FILTER (WHERE nc.state = 'failed') AS failed"
        " FROM nodes n LEFT JOIN node_configs nc ON nc.node_id = n.id"
        " GROUP BY n.id ORDER BY n.region, n.id")
    return [dict(r) for r in rows]


@api.get("/nodes/{node_id}")
async def node(p: P, node_id: str) -> dict:
    row = await p.pool.fetchrow("SELECT * FROM nodes WHERE id = $1", node_id)
    if row is None:
        raise NotFound("That node does not exist")
    rows = await p.pool.fetch(
        "SELECT c.name, nc.* FROM node_configs nc JOIN configs c ON c.id = nc.config_id"
        " WHERE nc.node_id = $1 ORDER BY c.name", node_id)
    return dict(row) | {"configs": [dict(r) for r in rows]}


@api.post("/nodes/{node_id}/mode")
async def node_mode(p: P, node_id: str, body: NodeMode) -> dict:
    """Simulate a fault. Workers apply it to the edge on their next probe."""
    done = await p.pool.fetchval("UPDATE nodes SET mode = $2 WHERE id = $1 RETURNING id",
                                 node_id, body.mode)
    if done is None:
        raise NotFound("That node does not exist")
    return await node(p, node_id)


@api.post("/nodes/{node_id}/sync", status_code=202)
async def sync_node(p: P, node_id: str) -> dict:
    data = await node(p, node_id)
    return {"queued": await p.enqueue(
        [p.sync_job(node_id, c["config_id"], c["name"]) for c in data["configs"]])}


# Jobs ----------------------------------------------------------------------------


@api.get("/jobs")
async def jobs(p: P, state: JobState | None = None, kind: JobKind | None = None,
               limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict:
    counts = dict(await p.pool.fetch("SELECT state, count(*) FROM jobs GROUP BY 1"))
    totals = await p.pool.fetchrow(
        "SELECT COALESCE(sum(attempts - 1) FILTER (WHERE attempts > 1), 0) AS retries,"
        " COALESCE(sum(recoveries), 0) AS recoveries FROM jobs")
    rows = await p.pool.fetch(
        "SELECT id, kind, subject, state, attempts, max_attempts, recoveries, run_at, last_error,"
        " created_at, finished_at FROM jobs WHERE ($1::text IS NULL OR state = $1)"
        " AND ($2::text IS NULL OR kind = $2) ORDER BY id DESC LIMIT $3", state, kind, limit)
    return {"counts": counts, **dict(totals), "items": [dict(r) for r in rows],
            "workers": await p.cache.workers()}


@api.post("/jobs/retry-failed", status_code=202)
async def retry_failed(p: P) -> dict:
    """Queue fresh copies of every failed job, then clear the originals."""
    async with p.pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            "DELETE FROM jobs WHERE state = 'dead' RETURNING kind, payload, subject, dedupe_key")
        count = await p.enqueue(
            [NewJob(r["kind"], r["dedupe_key"].split(":", 1)[1], r["payload"], r["subject"])
             for r in rows], conn)
    await p.cache.wake(count)
    return {"queued": count}


# Application ---------------------------------------------------------------------


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool, cache = await db.connect(settings), Cache(settings.redis_url)
        await db.migrate(pool)
        app.state.platform = Platform(pool, cache, settings)
        await app.state.platform.ensure_authority()
        yield
        await cache.close()
        await pool.close()

    app = FastAPI(title="CertMesh", version=__version__, lifespan=lifespan,
                  docs_url="/docs" if settings.env != "production" else None, redoc_url=None,
                  openapi_url="/openapi.json" if settings.env != "production" else None)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        if route is not None and hasattr(route, "methods"):
            app.state.requests.observe(route.path, request.method, response.status_code,
                                       time.perf_counter() - started)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        elif not request.url.path.startswith("/docs"):
            response.headers["Cache-Control"] = "no-cache"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;"
                " frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    for error, code in ((NotFound, 404), (Conflict, 409), (pki.CertificateError, 422)):
        app.add_exception_handler(
            error, lambda _, exc, code=code: JSONResponse({"detail": str(exc)}, code))

    app.state.requests = metrics.RequestStats()

    @app.get("/metrics", include_in_schema=False)
    async def prometheus(p: P, x_api_key: Annotated[str, Header()] = "",
                         authorization: Annotated[str, Header()] = "") -> PlainTextResponse:
        """Prometheus scrape target. Send the access key as X-API-Key or a bearer token."""
        expected = p.settings.api_key
        given = x_api_key or authorization.removeprefix("Bearer ").strip()
        if expected and not hmac.compare_digest(given.encode(), expected.encode()):
            raise HTTPException(401, "Enter a valid access key")
        body = metrics.render(await metrics.snapshot(p), await p.cache.stats(),
                              len(await p.cache.workers()), app.state.requests)
        return PlainTextResponse(body, media_type="text/plain; version=0.0.4")

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        """Process is up. Used by the load balancer, so it does not touch the database."""
        return {"ok": True}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(p: P):
        try:
            await p.pool.fetchval("SELECT 1")
        except Exception:
            logging.getLogger("certmesh.api").exception("database check failed")
            return JSONResponse({"database": False}, 503)
        return {"database": True, "redis": (await p.cache.stats())["up"]}

    app.include_router(api)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    return app
