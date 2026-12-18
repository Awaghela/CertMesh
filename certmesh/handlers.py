"""What each kind of job does.

A handler does its slow work first, then returns a function that writes the result. The worker
runs that function in the same transaction that closes the job.
"""

import asyncio
from collections.abc import Awaitable, Callable

from . import pki
from .edge import EdgeClient, EdgeRejected
from .queue import Job
from .services import Platform

Commit = Callable[..., Awaitable[None]]


class Outcome:
    def __init__(self, commit: Commit | None = None, drop: tuple[str, ...] = ()):
        self.commit, self.drop = commit, drop


class Permanent(Exception):
    """Retrying cannot help."""


async def validate_certificate(p: Platform, edge: EdgeClient, job: Job) -> Outcome:
    row = await p.pool.fetchrow(
        "SELECT id, hostname, pem, generation FROM certificates WHERE id = $1",
        job.payload["certificate_id"],
    )
    if row is None:
        return Outcome()
    trusted = await p.trusted()

    def work():
        cert = pki.parse(row["pem"])
        return p.check(cert, row["hostname"], trusted), p.next_check(cert)

    result, next_check = await asyncio.to_thread(work)

    async def commit(conn):
        await p.record_check(conn, row["id"], row["generation"], row["hostname"], result,
                             next_check)

    return Outcome(commit, (f"cert:{row['id']}",))


async def renew_certificate(p: Platform, edge: EdgeClient, job: Job) -> Outcome:
    row = await p.pool.fetchrow(
        "SELECT * FROM certificates WHERE id = $1", job.payload["certificate_id"]
    )
    if row is None:
        return Outcome()
    signer, trusted = await p.signer(), await p.trusted()

    def work():
        try:
            cert = pki.issue(signer, row["hostname"], days=90)
        except ValueError as exc:
            raise Permanent(f"Could not issue a certificate: {exc}") from exc
        return cert, pki.describe(cert), p.check(cert, row["hostname"], trusted)

    cert, info, result = await asyncio.to_thread(work)

    async def commit(conn):
        updated = await conn.fetchval(
            "UPDATE certificates SET pem=$3, fingerprint=$4, serial=$5, issuer=$6,"
            " key_algorithm=$7, not_before=$8, not_after=$9, generation = generation + 1,"
            " updated_at = now() WHERE id = $1 AND generation = $2 RETURNING generation",
            row["id"], row["generation"], *info.values(),
        )
        if updated is None:
            return
        await conn.execute(
            "INSERT INTO certificate_history (certificate_id, generation, fingerprint,"
            " not_before, not_after) VALUES ($1,$2,$3,$4,$5)",
            row["id"], row["generation"], row["fingerprint"], row["not_before"], row["not_after"],
        )
        await p.record_check(conn, row["id"], updated, row["hostname"], result,
                             p.next_check(cert))
        await p.event(conn, "certificate.renewed", row["hostname"],
                      f"Renewed until {info['not_after']:%d %b %Y}")

    return Outcome(commit, (f"cert:{row['id']}",))


async def sync_config(p: Platform, edge: EdgeClient, job: Job) -> Outcome:
    node_id, config_id = job.payload["node_id"], job.payload["config_id"]
    # Read the target at run time: a job that waited still delivers the newest version.
    version = await p.pool.fetchval(
        "SELECT desired_version FROM node_configs WHERE node_id = $1 AND config_id = $2",
        node_id, config_id,
    )
    body = await p.config_content(config_id, version) if version else None
    if body is None:
        return Outcome()
    try:
        reply = await edge.push_config(node_id, config_id, version, body["content"],
                                       body["checksum"])
    except EdgeRejected as exc:
        raise Permanent(str(exc)) from exc
    if reply["version"] == version and reply["checksum"] != body["checksum"]:
        raise Permanent("Node reports different content for this version")

    async def commit(conn):
        await conn.execute(
            "UPDATE node_configs SET applied_version = $3, last_error = NULL, updated_at = now(),"
            " state = CASE WHEN desired_version = $3 THEN 'synced' ELSE 'pending' END"
            " WHERE node_id = $1 AND config_id = $2 AND applied_version <= $3",
            node_id, config_id, reply["version"],
        )

    return Outcome(commit)


async def sync_gave_up(conn, job: Job, error: str) -> None:
    await conn.execute(
        "UPDATE node_configs SET state = 'failed', last_error = $3, updated_at = now()"
        " WHERE node_id = $1 AND config_id = $2 AND state <> 'synced'",
        job.payload["node_id"], job.payload["config_id"], error,
    )


HANDLERS = {
    "cert.validate": validate_certificate,
    "cert.renew": renew_certificate,
    "config.sync": sync_config,
}
GAVE_UP = {"config.sync": sync_gave_up}
