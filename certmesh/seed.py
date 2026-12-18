"""Synthetic fleet: certificates with a known correct status, nodes and configurations."""

import random
from dataclasses import dataclass
from datetime import timedelta

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa

from . import pki
from .services import Platform

REGIONS = ["us-east-1", "us-west-2", "eu-west-1", "ap-south-1", "sa-east-1"]
SERVICES = ["api", "auth", "billing", "cdn", "checkout", "docs", "events", "gateway", "images",
            "inbox", "ledger", "login", "maps", "media", "metrics", "orders", "payments",
            "profile", "push", "reports", "search", "shop", "status", "stream", "support",
            "uploads", "vault", "webhooks"]
DOMAINS = ["harborline.example", "northfield.example", "quillworks.example", "tidepool.example"]
OWNERS = ["payments", "identity", "platform", "growth", "data", "support"]

CONFIGS = {
    "tls-policy": ("Protocol versions and ciphers offered to clients", None, {
        "min_version": "1.2",
        "ciphers": ["TLS_AES_256_GCM_SHA384", "TLS_AES_128_GCM_SHA256",
                    "ECDHE-ECDSA-AES128-GCM-SHA256"],
        "session_tickets": True, "hsts_max_age": 15552000}),
    "cache-rules": ("How long edge nodes keep responses", None, {
        "default_ttl": 300, "static_ttl": 86400, "bypass": ["/login", "/checkout"]}),
    "rate-limits": ("Requests allowed per client", None, {
        "per_minute": 600, "burst": 120, "exempt": ["/healthz"]}),
    "origin-routing-eu": ("Origins for European traffic", "eu-west-1", {
        "primary": "eu1.origin.harborline.example",
        "fallback": "eu2.origin.harborline.example", "timeout_ms": 2500}),
}


@dataclass
class Synthetic:
    hostname: str
    cert: x509.Certificate
    expected: str
    owner: str
    environment: str
    auto_renew: bool


def _days_left(rng: random.Random, status: str) -> float:
    # Stay an hour clear of each boundary so a long run cannot change the right answer.
    low, high = {"valid": (31, 180), "expiring": (7.05, 29.9), "critical": (0.1, 6.9),
                 "expired": (-40, -0.1)}[status]
    if status != "valid":
        return rng.uniform(low, high)
    while not low <= (days := rng.gauss(88, 38)) <= high:
        pass
    return days


def synthetic_certificates(signer: pki.Authority, count: int, seed: int = 7) -> list[Synthetic]:
    """Most certificates are healthy; about 4% each are broken in a way validation must catch."""
    rng = random.Random(seed)
    rogue = pki.create_authority("Unknown Root")
    weak_rsa = rsa.generate_private_key(65537, 1024)  # shared: generating RSA keys is slow
    good_rsa = rsa.generate_private_key(65537, 2048)
    now = pki.utcnow()
    out = []
    for i in range(count):
        service = SERVICES[i % len(SERVICES)]
        region = rng.choice(REGIONS)
        hostname = f"{service}-{i // len(SERVICES) + 1}.{region}.{rng.choice(DOMAINS)}"
        kind = rng.choices(
            ["valid", "expiring", "critical", "expired", "untrusted", "hostname", "weak", "early"],
            [82, 8.5, 2.5, 3, 1.2, 1.2, 0.8, 0.8])[0]
        left = _days_left(rng, kind if kind in ("expiring", "critical", "expired") else "valid")
        end = now + timedelta(days=left)
        options = {"not_after": end, "not_before": min(end - timedelta(days=90),
                                                       now - timedelta(hours=1))}
        authority = signer
        if kind == "untrusted":
            authority = rogue
        elif kind == "hostname":
            options["san"] = f"old-{hostname}"
        elif kind == "weak":
            options["key"] = weak_rsa
        elif kind == "early":
            options["not_before"] = now + timedelta(days=rng.uniform(2, 20))
        elif rng.random() < 0.15:
            options["key"] = good_rsa
        elif rng.random() < 0.1:
            options["san"] = "*." + hostname.split(".", 1)[1]
        status = kind if kind in ("valid", "expiring", "critical", "expired") else "invalid"
        out.append(Synthetic(
            hostname, pki.issue(authority, hostname, **options), status,
            rng.choice(OWNERS), rng.choices(["production", "staging"], [80, 20])[0],
            status in ("valid", "expiring") and rng.random() < 0.6))
    return out


async def load_certificates(p: Platform, items: list[Synthetic]) -> None:
    def record(s: Synthetic) -> tuple:
        return (s.hostname, s.owner, s.environment, s.auto_renew, *pki.describe(s.cert).values())

    async with p.pool.acquire() as conn:
        await conn.copy_records_to_table(
            "certificates", records=[record(s) for s in items],
            columns=["hostname", "owner", "environment", "auto_renew", "pem", "fingerprint",
                     "serial", "issuer", "key_algorithm", "not_before", "not_after"])


async def load_nodes(p: Platform, count: int) -> None:
    rows = [(f"{REGIONS[i % len(REGIONS)]}-edge-{i // len(REGIONS) + 1:02d}",
             REGIONS[i % len(REGIONS)]) for i in range(count)]
    await p.pool.executemany("INSERT INTO nodes (id, region) VALUES ($1, $2)", rows)


async def seed(p: Platform, certificates: int = 5000, nodes: int = 120) -> bool:
    """Fill an empty database. Does nothing if it already holds certificates."""
    if await p.pool.fetchval("SELECT EXISTS (SELECT 1 FROM certificates)"):
        return False
    await load_certificates(p, synthetic_certificates(await p.signer(), certificates))
    await load_nodes(p, nodes)
    for name, (description, region, content) in CONFIGS.items():
        await p.create_config(name, description, region, content, "First version")
    tls = await p.pool.fetchval("SELECT id FROM configs WHERE name = 'tls-policy'")
    content = CONFIGS["tls-policy"][2]
    await p.publish(tls, content | {"hsts_max_age": 31536000}, "Raise HSTS to one year")
    await p.publish(tls, content | {"hsts_max_age": 31536000, "session_tickets": False},
                    "Turn off session tickets")
    return True


