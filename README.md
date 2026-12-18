# CertMesh

Distributed TLS certificate and configuration management. It validates certificates, warns before they expire, renews them, and keeps configuration in sync across simulated edge nodes.

**Stack:** Python, FastAPI, PostgreSQL, Redis, Docker, AWS ECS (Terraform)

![Overview](docs/overview.png)

## Run it

```
docker compose up --build
```

Open http://localhost:8000. The first start loads 5,000 synthetic certificates and 120 edge nodes.

## Features

- **Certificate validation:** trust chain, hostname, key strength, signature algorithm, start date and expiry
- **Expiration monitoring:** alerts at 30 days, 7 days and expiry, with automatic renewal
- **Versioned configuration:** publish, roll back, and sync to every node, with drift repair
- **Concurrent workers:** a PostgreSQL job queue (`FOR UPDATE SKIP LOCKED`), 16 jobs per worker
- **Fault tolerance:** retries with backoff, leases that recover jobs from crashed workers
- **Redis caching:** fails open, so the app keeps working if Redis goes down
- **Metrics:** a dashboard page and a Prometheus endpoint at `/metrics`

## Benchmark

`python -m bench.benchmark` runs the API, workers and edge nodes against PostgreSQL and Redis. It makes 8% of edge requests fail, kills 3 workers, then audits every record.

| Metric | Result |
|---|---|
| Certificates | 5,200, all given the correct status |
| Operations | 10,400, all finished |
| Throughput | 334 operations per second |
| Retries | 274 |
| Jobs recovered from killed workers | 39 |
| Read latency | median 22 ms, 95th percentile 59 ms |

Measured on one 2-core machine.

## Deploy to AWS

`infra/terraform` deploys to ECS Fargate with RDS and ElastiCache, for about $3 a day. For a cheaper setup that stays online, see [the hybrid guide](docs/deploy-hybrid.md): workers on AWS ECS, everything else on Railway. `scripts/aws-demo.sh` deploys it, runs the benchmark on AWS, and deletes it.

```
cp infra/terraform/example.tfvars infra/terraform/my.tfvars   # set allowed_cidrs to your IP
scripts/aws-demo.sh up
scripts/aws-demo.sh seed
scripts/aws-demo.sh benchmark
scripts/aws-demo.sh down
```

## Develop

```
pip install -r requirements.txt -e ".[dev]"
pytest
```

Tests need PostgreSQL and Redis running locally. Settings are environment variables starting with `CERTMESH_`; see `certmesh/config.py`.

## Limits

Edge nodes are simulated. Revocation (CRL, OCSP) is not checked. One shared access key, no user accounts.

Includes Preact (MIT), htm (Apache 2.0), and the Fraunces and Red Hat fonts (SIL Open Font License 1.1).
