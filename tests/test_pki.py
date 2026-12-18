from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from certmesh import pki
from certmesh.config import Settings
from certmesh.seed import synthetic_certificates

CA = pki.create_authority("Test CA")
HOST = "api.example.com"


def status(cert, host=HOST, authorities=(CA,), **kw):
    return pki.validate(cert, host, list(authorities), **kw).status


@pytest.mark.parametrize(("days", "expected"), [
    (60, "valid"), (29, "expiring"), (6, "critical"), (-1, "expired")])
def test_status_follows_expiry(days, expected):
    now = pki.utcnow()
    cert = pki.issue(CA, HOST, not_before=now - timedelta(days=90),
                     not_after=now + timedelta(days=days))
    assert status(cert) == expected


def test_boundaries_are_inclusive():
    cert = pki.issue(CA, HOST)
    end = cert.not_valid_after_utc
    assert status(cert, now=end - timedelta(days=30)) == "expiring"
    assert status(cert, now=end - timedelta(days=30, seconds=1)) == "valid"
    assert status(cert, now=end - timedelta(days=7)) == "critical"
    assert status(cert, now=end) == "expired"


def test_untrusted_issuer_with_the_same_name_is_rejected():
    assert status(pki.issue(pki.create_authority("Test CA"), HOST)) == "invalid"


def test_weak_key_wrong_host_and_future_start_are_invalid():
    assert status(pki.issue(CA, HOST, key=rsa.generate_private_key(65537, 1024))) == "invalid"
    assert status(pki.issue(CA, HOST, san="other.example.com")) == "invalid"
    soon = pki.utcnow() + timedelta(days=1)
    assert status(pki.issue(CA, HOST, not_before=soon)) == "invalid"


@pytest.mark.parametrize(("pattern", "host", "expected"), [
    ("a.example.com", "a.example.com", True),
    ("*.example.com", "a.example.com", True),
    ("*.example.com", "a.b.example.com", False),
    ("*.example.com", "example.com", False),
    ("b.example.com", "a.example.com", False)])
def test_wildcards_cover_one_label(pattern, host, expected):
    assert pki.hostname_matches(pattern, host) is expected


def test_authority_key_needs_the_right_master_key():
    sealed = pki.seal_key(CA.key, "right")
    assert pki.open_key(sealed, "right").private_numbers() == CA.key.private_numbers()
    with pytest.raises(Exception):  # noqa: B017
        pki.open_key(sealed, "wrong")


def test_private_keys_are_refused():
    with pytest.raises(pki.CertificateError, match="Private keys"):
        pki.parse("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----")


def test_next_check_lands_on_the_next_boundary():
    now = pki.utcnow()
    moment = pki.next_check(now - timedelta(days=1), now + timedelta(days=30, hours=2), now,
                            expiring_days=30, critical_days=7, interval_hours=24)
    assert moment == now + timedelta(hours=2, seconds=1)


def test_synthetic_labels_agree_with_validation():
    for item in synthetic_certificates(CA, 600, seed=3):
        assert status(item.cert, item.hostname) == item.expected


def test_production_refuses_default_secrets():
    with pytest.raises(ValueError, match="API_KEY"):
        Settings(_env_file=None, env="production")
    with pytest.raises(ValueError, match="MASTER_KEY"):
        Settings(_env_file=None, env="production", api_key="x" * 32)
