"""Certificate issuing and validation. Pure functions: no database, no network."""

import base64
import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HOSTNAME = re.compile(
    r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
)
WEAK_HASHES = {"md5", "sha1"}


class CertificateError(ValueError):
    """The supplied certificate or hostname cannot be used."""


@dataclass
class Authority:
    cert: x509.Certificate
    key: ec.EllipticCurvePrivateKey | None = None


@dataclass
class Result:
    status: str
    checks: list[dict] = field(default_factory=list)

    @property
    def problems(self) -> list[str]:
        return [c["detail"] for c in self.checks if not c["ok"]]


def utcnow() -> datetime:
    return datetime.now(UTC)


def normalize_hostname(value: str) -> str:
    value = value.strip().lower().rstrip(".")
    if len(value) > 253 or not HOSTNAME.match(value):
        raise CertificateError(f"'{value[:80]}' is not a valid hostname")
    return value


# Authority key protection ------------------------------------------------------


def _fernet(master_key: str) -> Fernet:
    digest = hashlib.scrypt(
        master_key.encode(), salt=b"certmesh-ca-v1", n=2**14, r=8, p=1, dklen=32
    )
    return Fernet(base64.urlsafe_b64encode(digest))


def seal_key(key: ec.EllipticCurvePrivateKey, master_key: str) -> bytes:
    der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return _fernet(master_key).encrypt(der)


def open_key(sealed: bytes, master_key: str) -> ec.EllipticCurvePrivateKey:
    return serialization.load_der_private_key(_fernet(master_key).decrypt(sealed), None)


# Issuing -----------------------------------------------------------------------


def create_authority(name: str) -> Authority:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "CertMesh"),
            x509.NameAttribute(NameOID.COMMON_NAME, name),
        ]
    )
    now = utcnow()
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=900))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return Authority(cert, key)


def issue(
    authority: Authority,
    hostname: str,
    *,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    days: int = 90,
    san: str | None = None,
    key=None,
) -> x509.Certificate:
    """Issue a server certificate.

    The edge fleet is simulated, so the leaf private key is thrown away rather than stored.
    """
    now = utcnow()
    not_before = not_before or now - timedelta(minutes=5)
    not_after = not_after or now + timedelta(days=days)
    key = key or ec.generate_private_key(ec.SECP256R1())
    names = [x509.DNSName(san or hostname)]
    return (
        x509.CertificateBuilder()
        # Common names are limited to 64 characters; the SAN is what clients match on.
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, (san or hostname)[:64])]))
        .issuer_name(authority.cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(authority.key, hashes.SHA256())
    )


# Reading -----------------------------------------------------------------------


def to_pem(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def parse(pem: str) -> x509.Certificate:
    if "PRIVATE KEY" in pem:
        raise CertificateError("Paste only the certificate. Private keys must not be uploaded.")
    try:
        return x509.load_pem_x509_certificate(pem.strip().encode())
    except ValueError as exc:
        raise CertificateError("This is not a readable PEM certificate") from exc


def _key_algorithm(cert: x509.Certificate) -> str:
    key = cert.public_key()
    if isinstance(key, rsa.RSAPublicKey):
        return f"RSA {key.key_size}"
    if isinstance(key, ec.EllipticCurvePublicKey):
        return f"ECDSA {key.curve.name}"
    if isinstance(key, ed25519.Ed25519PublicKey):
        return "Ed25519"
    return type(key).__name__


def describe(cert: x509.Certificate) -> dict:
    """Columns stored for a certificate."""
    common = cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
    return {
        "pem": to_pem(cert),
        "fingerprint": cert.fingerprint(hashes.SHA256()).hex(),
        "serial": format(cert.serial_number, "x"),
        "issuer": str(common[0].value) if common else cert.issuer.rfc4514_string(),
        "key_algorithm": _key_algorithm(cert),
        "not_before": cert.not_valid_before_utc,
        "not_after": cert.not_valid_after_utc,
    }


def names(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    return [n.lower() for n in san.get_values_for_type(x509.DNSName)]


def hostname_matches(pattern: str, hostname: str) -> bool:
    """RFC 6125: a wildcard covers exactly one left-most label."""
    if pattern == hostname:
        return True
    if not pattern.startswith("*."):
        return False
    label, _, parent = hostname.partition(".")
    return bool(label) and parent == pattern[2:]


# Validation --------------------------------------------------------------------


def _trusted(cert: x509.Certificate, authorities: list[Authority]) -> tuple[bool, str]:
    for authority in authorities:
        if authority.cert.subject != cert.issuer:
            continue
        try:
            cert.verify_directly_issued_by(authority.cert)
            return True, "Signed by a trusted authority"
        except (InvalidSignature, ValueError, TypeError):
            continue
    return False, "Not signed by a trusted authority"


def _strong_key(cert: x509.Certificate) -> tuple[bool, str]:
    key, label = cert.public_key(), _key_algorithm(cert)
    if isinstance(key, rsa.RSAPublicKey):
        ok = key.key_size >= 2048
    elif isinstance(key, ec.EllipticCurvePublicKey):
        ok = key.curve.key_size >= 256
    else:
        ok = isinstance(key, ed25519.Ed25519PublicKey)
    return ok, f"{label} key" if ok else f"{label} key is too weak"


def validate(
    cert: x509.Certificate,
    hostname: str,
    authorities: list[Authority],
    *,
    now: datetime | None = None,
    expiring_days: int = 30,
    critical_days: int = 7,
) -> Result:
    """Run every check and reduce them to one status.

    Order of severity: expired, invalid, critical, expiring, valid.
    """
    now = now or utcnow()
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    add("Trust", *_trusted(cert, authorities))

    covered = names(cert)
    ok = any(hostname_matches(n, hostname) for n in covered)
    shown = ", ".join(covered[:3]) or "no names"
    add("Hostname", ok, f"Covers {hostname}" if ok else f"Issued for {shown}, not {hostname}")

    add("Key strength", *_strong_key(cert))

    algorithm = cert.signature_hash_algorithm
    name = algorithm.name if algorithm else "ed25519"
    ok = name not in WEAK_HASHES
    add("Signature", ok, f"Signed with {name.upper()}" + ("" if ok else ", which is broken"))

    started = now >= cert.not_valid_before_utc
    add("Start date", started, "Already in effect" if started else "Not valid yet")

    sound = all(c["ok"] for c in checks)
    left = cert.not_valid_after_utc - now
    expired = left <= timedelta(0)
    days = (-left if expired else left).days
    span = "Less than a day" if days == 0 else "1 day" if days == 1 else f"{days} days"
    add("Expiry", not expired, f"Expired {span.lower()} ago" if expired else f"{span} left")

    if expired:
        status = "expired"
    elif not sound:
        status = "invalid"
    elif left <= timedelta(days=critical_days):
        status = "critical"
    elif left <= timedelta(days=expiring_days):
        status = "expiring"
    else:
        status = "valid"
    return Result(status, checks)


def next_check(not_before, not_after, now, *, expiring_days, critical_days, interval_hours):
    """Check again at the regular interval, or sooner if a status boundary falls before it."""
    moments = [now + timedelta(hours=interval_hours)]
    for boundary in (
        not_before,
        not_after - timedelta(days=expiring_days),
        not_after - timedelta(days=critical_days),
        not_after,
    ):
        if boundary > now:
            moments.append(boundary + timedelta(seconds=1))
    return min(moments)
