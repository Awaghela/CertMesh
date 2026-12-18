"""Operational metrics: request timing, live queue statistics and the latest benchmark."""

import bisect
import json
from collections import defaultdict, deque
from pathlib import Path

from .services import Platform

BENCHMARK_FILE = Path(__file__).parent / "data" / "benchmark.json"
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
STATUSES = ("valid", "expiring", "critical", "expired", "invalid", "pending")


class RequestStats:
    """Request durations for this API process, as a Prometheus histogram plus recent samples."""

    def __init__(self) -> None:
        self.series: dict[tuple, list] = defaultdict(lambda: [[0] * (len(BUCKETS) + 1), 0.0, 0])
        self.recent: deque[float] = deque(maxlen=2000)

    def observe(self, route: str, method: str, status: int, seconds: float) -> None:
        entry = self.series[(route, method, str(status))]
        entry[0][bisect.bisect_left(BUCKETS, seconds)] += 1
        entry[1] += seconds
        entry[2] += 1
        if route.startswith("/api"):
            self.recent.append(seconds)

    def summary(self) -> dict | None:
        data = sorted(self.recent)
        if not data:
            return None

        def pick(q: float) -> float:
            return round(data[min(len(data) - 1, int(q * len(data)))] * 1000, 1)

        return {"requests": len(data), "p50_ms": pick(0.5), "p95_ms": pick(0.95)}

    def render(self) -> list[str]:
        name = "certmesh_http_request_duration_seconds"
        lines = [f"# HELP {name} Time to answer HTTP requests, measured in this API process.",
                 f"# TYPE {name} histogram"]
        for (route, method, status), (buckets, total, count) in sorted(self.series.items()):
            labels = f'route="{route}",method="{method}",status="{status}"'
            running = 0
            for bound, n in zip(BUCKETS, buckets, strict=False):
                running += n
                lines.append(f'{name}_bucket{{{labels},le="{bound}"}} {running}')
            lines.append(f'{name}_bucket{{{labels},le="+Inf"}} {count}')
            lines.append(f"{name}_sum{{{labels}}} {total:.6f}")
            lines.append(f"{name}_count{{{labels}}} {count}")
        return lines


def benchmark(path: Path = BENCHMARK_FILE) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


async def snapshot(p: Platform) -> dict:
    """Current state of the platform, and what the workers did in the last hour."""
    duration = "extract(epoch FROM finished_at - created_at)::float8"
    async with p.pool.acquire() as c:
        certs = dict(await c.fetch("SELECT status, count(*) FROM certificates GROUP BY 1"))
        jobs = await c.fetch(
            "SELECT kind, state, count(*) AS n FROM jobs GROUP BY 1, 2 ORDER BY 1, 2")
        totals = await c.fetchrow(
            "SELECT COALESCE(sum(attempts - 1) FILTER (WHERE attempts > 1), 0) AS retries,"
            " COALESCE(sum(recoveries), 0) AS recoveries FROM jobs")
        nodes = dict(await c.fetch("SELECT health, count(*) FROM nodes GROUP BY 1"))
        sync = dict(await c.fetch("SELECT state, count(*) FROM node_configs GROUP BY 1"))
        alerts = await c.fetchval("SELECT count(*) FROM alerts WHERE resolved_at IS NULL")
        recent = "FROM jobs WHERE finished_at > now() - interval '1 hour'" \
                 " AND state IN ('succeeded', 'dead')"
        hour = await c.fetchrow(
            "SELECT count(*) FILTER (WHERE state = 'succeeded') AS succeeded,"
            " count(*) FILTER (WHERE state = 'dead') AS failed,"
            " count(*) FILTER (WHERE state = 'succeeded' AND attempts > 1) AS retried,"
            f" percentile_cont(0.5) WITHIN GROUP (ORDER BY {duration})"
            "   FILTER (WHERE state = 'succeeded') AS p50,"
            f" percentile_cont(0.95) WITHIN GROUP (ORDER BY {duration})"
            f"   FILTER (WHERE state = 'succeeded') AS p95 {recent}")
        kinds = await c.fetch(
            "SELECT kind, count(*) FILTER (WHERE state = 'succeeded') AS succeeded,"
            " count(*) FILTER (WHERE state = 'dead') AS failed,"
            " COALESCE(sum(attempts - 1), 0) AS retries,"
            f" percentile_cont(0.95) WITHIN GROUP (ORDER BY {duration})"
            f"   FILTER (WHERE state = 'succeeded') AS p95 {recent} GROUP BY kind ORDER BY kind")
    waiting = sum(r["n"] for r in jobs if r["state"] in ("queued", "running"))
    return {
        "certificates": {s: certs.get(s, 0) for s in STATUSES},
        "jobs": [dict(r) for r in jobs],
        "waiting": waiting,
        "retries": totals["retries"],
        "recoveries": totals["recoveries"],
        "nodes": {s: nodes.get(s, 0) for s in ("online", "offline", "unknown")},
        "sync": {s: sync.get(s, 0) for s in ("synced", "pending", "failed")},
        "open_alerts": alerts,
        "last_hour": dict(hour),
        "by_kind": [dict(r) for r in kinds],
    }


def render(snap: dict, cache: dict, workers: int, requests: RequestStats) -> str:
    """Prometheus text exposition format."""
    out: list[str] = []

    def gauge(name: str, help_text: str, values: list[tuple[dict, float]]) -> None:
        out.append(f"# HELP {name} {help_text}")
        out.append(f"# TYPE {name} gauge")
        for labels, value in values:
            text = ",".join(f'{k}="{v}"' for k, v in labels.items())
            out.append(f"{name}{{{text}}} {value}" if text else f"{name} {value}")

    gauge("certmesh_certificates", "Tracked certificates by status.",
          [({"status": s}, n) for s, n in snap["certificates"].items()])
    gauge("certmesh_jobs", "Jobs kept in the queue table, by kind and state.",
          [({"kind": r["kind"], "state": r["state"]}, r["n"]) for r in snap["jobs"]])
    gauge("certmesh_job_retries", "Retries across all jobs still kept.", [({}, snap["retries"])])
    gauge("certmesh_job_recoveries", "Jobs taken back from workers that stopped.",
          [({}, snap["recoveries"])])
    gauge("certmesh_nodes", "Edge nodes by health.",
          [({"health": h}, n) for h, n in snap["nodes"].items()])
    gauge("certmesh_config_targets", "Node and configuration pairs by sync state.",
          [({"state": s}, n) for s, n in snap["sync"].items()])
    gauge("certmesh_alerts_open", "Open certificate alerts.", [({}, snap["open_alerts"])])
    gauge("certmesh_workers", "Workers that reported in the last 15 seconds.", [({}, workers)])
    gauge("certmesh_cache_up", "1 when Redis answers.", [({}, int(cache["up"]))])
    for name in ("hits", "misses"):
        out.append(f"# TYPE certmesh_cache_{name}_total counter")
        out.append(f"certmesh_cache_{name}_total {cache[name]}")
    out.extend(requests.render())
    return "\n".join(out) + "\n"
