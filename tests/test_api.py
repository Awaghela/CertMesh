from certmesh import pki, seed


async def issue(client, hostname="api.example.com", **extra):
    return await client.post("/api/certificates/issue", json={"hostname": hostname, **extra})


async def test_key_is_required_when_configured(client, platform, monkeypatch):
    monkeypatch.setattr(platform.settings, "api_key", "s3cret")
    assert (await client.get("/api/overview")).status_code == 401
    assert (await client.get("/api/overview", headers={"X-API-Key": "nope"})).status_code == 401
    assert (await client.get("/api/overview", headers={"X-API-Key": "s3cret"})).status_code == 200
    assert (await client.get("/healthz")).status_code == 200


async def test_issue_search_and_remove(client):
    created = await issue(client, "API.Example.com")
    assert created.status_code == 201
    cert = created.json()
    assert (cert["hostname"], cert["status"]) == ("api.example.com", "valid")
    assert (await issue(client)).status_code == 409
    found = (await client.get("/api/certificates?search=API.ex")).json()
    assert found["total"] == 1
    assert (await client.get("/api/certificates?search=%25")).json()["total"] == 0
    assert (await client.delete(f"/api/certificates/{cert['id']}")).status_code == 204
    assert (await client.get(f"/api/certificates/{cert['id']}")).status_code == 404


async def test_import_flags_a_foreign_certificate_and_rejects_bad_input(client):
    pem = pki.to_pem(pki.issue(pki.create_authority("Elsewhere"), "shop.example.com"))
    body = {"hostname": "shop.example.com", "pem": pem}
    assert (await client.post("/api/certificates/import", json=body)).json()["status"] == "invalid"
    for bad in ({"pem": "nonsense", "hostname": "b.example.com"},
                {"pem": pem, "hostname": "no spaces"}):
        assert (await client.post("/api/certificates/import", json=bad)).status_code == 422


async def test_cached_certificate_is_refreshed_after_a_change(client):
    cert_id = (await issue(client, auto_renew=True)).json()["id"]
    assert (await client.get(f"/api/certificates/{cert_id}")).json()["auto_renew"] is True
    await client.patch(f"/api/certificates/{cert_id}", json={"auto_renew": False})
    assert (await client.get(f"/api/certificates/{cert_id}")).json()["auto_renew"] is False


async def test_config_versions_conflicts_and_rollback(client, platform):
    await seed.load_nodes(platform, 5)
    made = await client.post("/api/configs", json={"name": "limits", "content": {"rps": 1}})
    url = f"/api/configs/{made.json()['id']}"
    body = {"content": {"rps": 2}, "expected_version": 1}
    assert (await client.post(f"{url}/versions", json=body)).json() == {"version": 2}
    late = {"content": {"rps": 3}, "expected_version": 1}
    stale = await client.post(f"{url}/versions", json=late)
    assert stale.status_code == 409
    same = await client.post(f"{url}/versions", json={"content": {"rps": 2}})
    assert same.status_code == 409
    assert (await client.post(f"{url}/rollback", json={"version": 1})).json() == {"version": 3}
    config = (await client.get(url)).json()
    assert config["versions"][0]["content"] == {"rps": 1}
    assert {n["desired_version"] for n in config["nodes"]} == {3}


async def test_failed_jobs_can_be_retried(client, platform, worker, edge):
    from .test_platform import drain
    await seed.load_nodes(platform, 2)
    for node in ("us-east-1-edge-01", "us-west-2-edge-01"):
        edge.modes[node] = "offline"
    await client.post("/api/configs", json={"name": "limits", "content": {}})
    await drain(worker)
    assert (await client.get("/api/jobs?state=dead")).json()["counts"]["dead"] == 2
    edge.modes.clear()
    assert (await client.post("/api/jobs/retry-failed")).json() == {"queued": 2}
    await drain(worker)
    assert (await client.get("/api/configs")).json()[0]["synced"] == 2


async def test_dashboard_endpoints_answer_on_an_empty_database(client):
    for path in ("overview", "horizon", "throughput", "events", "alerts", "certificates",
                 "configs", "nodes", "jobs", "session"):
        assert (await client.get(f"/api/{path}")).status_code == 200, path
    page = await client.get("/")
    assert page.status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert (await client.get("/readyz")).json() == {"database": True, "redis": True}


async def test_metrics_page_data_and_prometheus(client, platform, monkeypatch):
    await issue(client)
    data = (await client.get("/api/metrics")).json()
    assert data["live"]["certificates"]["valid"] == 1
    assert data["live"]["api"]["requests"] >= 1
    assert "benchmark" in data
    text = (await client.get("/metrics")).text
    assert 'certmesh_certificates{status="valid"} 1' in text
    assert 'certmesh_http_request_duration_seconds_bucket{route="/api/certificates/issue"' in text
    monkeypatch.setattr(platform.settings, "api_key", "s3cret")
    assert (await client.get("/metrics")).status_code == 401
    ok = await client.get("/metrics", headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200
