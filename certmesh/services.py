"""Business operations shared by the API, the workers and the scheduler."""

import asyncio
import hashlib
import json

import asyncpg

from . import pki, queue
from .cache import Cache
from .config import Settings

ALERT_LEVELS = {"expiring": "warning", "critical": "critical", "expired": "critical",
                "invalid": "critical"}


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


def checksum(content: dict) -> str:
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class Platform:
    """Holds the connections and settings every operation needs."""

    def __init__(self, pool: asyncpg.Pool, cache: Cache, settings: Settings):
        self.pool, self.cache, self.settings = pool, cache, settings
        self._signer: pki.Authority | None = None
        self._trusted: list[pki.Authority] = []
        self._lock = asyncio.Lock()

    # Authorities ---------------------------------------------------------------

    async def ensure_authority(self) -> None:
        """Create the issuing authority on first start."""
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(72002)")
            if await conn.fetchval("SELECT count(*) FROM authorities"):
                return
            ca = pki.create_authority("CertMesh Issuing CA 1")
            sealed = await asyncio.to_thread(pki.seal_key, ca.key, self.settings.master_key)
            await conn.execute(
                "INSERT INTO authorities (name, cert_pem, key_enc) VALUES ($1, $2, $3)",
                "CertMesh Issuing CA 1", pki.to_pem(ca.cert), sealed,
            )

    async def trusted(self) -> list[pki.Authority]:
        if not self._trusted:
            rows = await self.pool.fetch("SELECT cert_pem FROM authorities ORDER BY id")
            self._trusted = [pki.Authority(pki.parse(r["cert_pem"])) for r in rows]
        return self._trusted

    async def signer(self) -> pki.Authority:
        async with self._lock:
            if self._signer is None:
                row = await self.pool.fetchrow(
                    "SELECT cert_pem, key_enc FROM authorities ORDER BY id DESC LIMIT 1"
                )
                key = await asyncio.to_thread(
                    pki.open_key, row["key_enc"], self.settings.master_key
                )
                self._signer = pki.Authority(pki.parse(row["cert_pem"]), key)
            return self._signer

    # Queue ---------------------------------------------------------------------

    async def enqueue(
        self, jobs: list[queue.NewJob], conn: asyncpg.Connection | None = None
    ) -> int:
        """Pass `conn` to enqueue inside an open transaction, then call cache.wake() after it."""
        if conn is not None:
            return await queue.enqueue(conn, jobs, self.settings.job_max_attempts)
        async with self.pool.acquire() as own, own.transaction():
            count = await queue.enqueue(own, jobs, self.settings.job_max_attempts)
        await self.cache.wake(count)
        return count

    @staticmethod
    def validate_job(cert_id: int, hostname: str) -> queue.NewJob:
        return queue.NewJob("cert.validate", str(cert_id), {"certificate_id": cert_id}, hostname)

    @staticmethod
    def renew_job(cert_id: int, hostname: str) -> queue.NewJob:
        return queue.NewJob("cert.renew", str(cert_id), {"certificate_id": cert_id}, hostname)

    @staticmethod
    def sync_job(node_id: str, config_id: int, name: str) -> queue.NewJob:
        return queue.NewJob(
            "config.sync", f"{node_id}:{config_id}",
            {"node_id": node_id, "config_id": config_id}, f"{name} to {node_id}",
        )

    # Certificates --------------------------------------------------------------

    def check(self, cert, hostname: str, trusted: list[pki.Authority]) -> pki.Result:
        s = self.settings
        return pki.validate(cert, hostname, trusted, expiring_days=s.expiring_days,
                            critical_days=s.critical_days)

    def next_check(self, cert):
        s = self.settings
        return pki.next_check(
            cert.not_valid_before_utc, cert.not_valid_after_utc, pki.utcnow(),
            expiring_days=s.expiring_days, critical_days=s.critical_days,
            interval_hours=s.validation_interval_hours,
        )

    async def add_certificate(self, hostname: str, cert, owner: str, environment: str,
                              auto_renew: bool) -> int:
        info = pki.describe(cert)
        result = self.check(cert, hostname, await self.trusted())
        async with self.pool.acquire() as conn, conn.transaction():
            try:
                cert_id = await conn.fetchval(
                    "INSERT INTO certificates (hostname, owner, environment, auto_renew, pem,"
                    " fingerprint, serial, issuer, key_algorithm, not_before, not_after)"
                    " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) RETURNING id",
                    hostname, owner, environment, auto_renew, *info.values(),
                )
            except asyncpg.UniqueViolationError as exc:
                raise Conflict(f"{hostname} is already being tracked") from exc
            await self.record_check(conn, cert_id, 1, hostname, result, self.next_check(cert))
            await self.event(conn, "certificate.added", hostname, "Certificate added")
        await self.cache.drop("overview", "horizon")
        return cert_id

    async def record_check(self, conn, cert_id: int, generation: int, hostname: str,
                           result: pki.Result, next_check) -> None:
        """Store a validation result and open, update or resolve the certificate's alert."""
        old = await conn.fetchval(
            "SELECT status FROM certificates WHERE id = $1 AND generation = $2 FOR UPDATE",
            cert_id, generation,
        )
        if old is None:
            return  # deleted or renewed since the check started; its own job covers it
        await conn.execute(
            "UPDATE certificates SET status = $2, checks = $3, last_checked_at = now(),"
            " next_check_at = $4, updated_at = now() WHERE id = $1",
            cert_id, result.status, result.checks, next_check,
        )
        level = ALERT_LEVELS.get(result.status)
        if level:
            await conn.execute(
                "INSERT INTO alerts (certificate_id, level, message) VALUES ($1, $2, $3)"
                " ON CONFLICT (certificate_id) WHERE resolved_at IS NULL DO UPDATE SET"
                " message = EXCLUDED.message, level = EXCLUDED.level,"
                # Getting worse re-opens an alert someone had already acknowledged.
                " acknowledged_at = CASE WHEN alerts.level = EXCLUDED.level"
                " THEN alerts.acknowledged_at END",
                cert_id, level, (result.problems or [result.checks[-1]["detail"]])[0],
            )
        else:
            await conn.execute(
                "UPDATE alerts SET resolved_at = now()"
                " WHERE certificate_id = $1 AND resolved_at IS NULL", cert_id,
            )
        if old not in ("pending", result.status):
            await self.event(conn, "certificate.status", hostname,
                             f"Changed from {old} to {result.status}")

    async def event(self, conn, kind: str, subject: str, message: str) -> None:
        await conn.execute(
            "INSERT INTO events (kind, subject, message) VALUES ($1, $2, $3)",
            kind, subject, message,
        )

    # Configurations ------------------------------------------------------------

    async def create_config(self, name: str, description: str, region: str | None,
                            content: dict, note: str) -> int:
        async with self.pool.acquire() as conn, conn.transaction():
            try:
                config_id = await conn.fetchval(
                    "INSERT INTO configs (name, description, region) VALUES ($1,$2,$3)"
                    " RETURNING id", name, description, region,
                )
            except asyncpg.UniqueViolationError as exc:
                raise Conflict(f"A configuration named {name} already exists") from exc
            count = await self._publish(conn, config_id, content, note)
        await self.cache.wake(count)
        await self.cache.drop("overview")
        return config_id

    async def publish(self, config_id: int, content: dict, note: str,
                      expected_version: int | None = None) -> int:
        """Publish a new version and queue a sync to every targeted node."""
        async with self.pool.acquire() as conn, conn.transaction():
            count = await self._publish(conn, config_id, content, note, expected_version)
            version = await conn.fetchval(
                "SELECT current_version FROM configs WHERE id = $1", config_id)
        await self.cache.wake(count)
        await self.cache.drop("overview")
        return version

    async def rollback(self, config_id: int, to_version: int) -> int:
        """Restore old content as a new version, so version numbers only ever go up."""
        row = await self.pool.fetchrow(
            "SELECT content FROM config_versions WHERE config_id = $1 AND version = $2",
            config_id, to_version,
        )
        if row is None:
            raise NotFound("That version does not exist")
        return await self.publish(config_id, row["content"], f"Restored version {to_version}")

    async def _publish(self, conn, config_id, content, note, expected=None) -> int:
        config = await conn.fetchrow("SELECT * FROM configs WHERE id = $1 FOR UPDATE", config_id)
        if config is None:
            raise NotFound("That configuration does not exist")
        current = config["current_version"]
        if expected is not None and expected != current:
            raise Conflict(
                f"Version {current} was published while you were editing. Reload and try again."
            )
        digest = checksum(content)
        if current and digest == await conn.fetchval(
            "SELECT checksum FROM config_versions WHERE config_id = $1 AND version = $2",
            config_id, current,
        ):
            raise Conflict(f"This is identical to version {current}, nothing to publish")
        version = current + 1
        await conn.execute(
            "INSERT INTO config_versions (config_id, version, content, checksum, note)"
            " VALUES ($1,$2,$3,$4,$5)", config_id, version, content, digest, note,
        )
        await conn.execute(
            "UPDATE configs SET current_version = $2, updated_at = now() WHERE id = $1",
            config_id, version,
        )
        nodes = await conn.fetch(
            "INSERT INTO node_configs (node_id, config_id, desired_version)"
            " SELECT id, $1, $2 FROM nodes WHERE $3::text IS NULL OR region = $3 ORDER BY id"
            " ON CONFLICT (node_id, config_id) DO UPDATE SET desired_version = $2,"
            " state = 'pending', last_error = NULL, updated_at = now() RETURNING node_id",
            config_id, version, config["region"],
        )
        await self.event(conn, "config.published", config["name"],
                         f"Version {version} sent to {len(nodes)} nodes")
        return await self.enqueue(
            [self.sync_job(n["node_id"], config_id, config["name"]) for n in nodes], conn
        )

    async def config_content(self, config_id: int, version: int) -> dict | None:
        """Versions never change, so they cache well: one read serves a whole rollout."""
        async def load():
            row = await self.pool.fetchrow(
                "SELECT content, checksum FROM config_versions WHERE config_id=$1 AND version=$2",
                config_id, version,
            )
            return dict(row) if row else None

        return await self.cache.get_or_load(f"config:{config_id}:{version}", 3600, load)
