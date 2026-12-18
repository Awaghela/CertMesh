"""Command line: python -m certmesh [api|worker|edge|migrate|seed|benchmark]"""

import argparse
import asyncio
import logging
import runpy
import sys

import uvicorn

from . import db, seed, worker
from .cache import Cache
from .config import get_settings
from .services import Platform


async def with_platform(action) -> None:
    settings = get_settings()
    pool, cache = await db.connect(settings), Cache(settings.redis_url)
    try:
        await db.migrate(pool)
        platform = Platform(pool, cache, settings)
        await platform.ensure_authority()
        await action(platform)
    finally:
        await cache.close()
        await pool.close()


def main() -> None:
    if sys.argv[1:2] == ["benchmark"]:
        # Hand over to bench/benchmark.py, which ships next to the package in the image.
        sys.argv = ["bench.benchmark", *sys.argv[2:]]
        runpy.run_module("bench.benchmark", run_name="__main__", alter_sys=True)
        return
    parser = argparse.ArgumentParser(prog="certmesh")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, port in (("api", 8000), ("edge", 9000)):
        command = commands.add_parser(name)
        command.add_argument("--host", default="127.0.0.1")
        command.add_argument("--port", type=int, default=port)
    commands.add_parser("worker")
    commands.add_parser("migrate")
    fill = commands.add_parser("seed")
    fill.add_argument("--certificates", type=int, default=5000)
    fill.add_argument("--nodes", type=int, default=120)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.command == "api":
        uvicorn.run("certmesh.api:create_app", factory=True, host=args.host, port=args.port,
                    access_log=False)
    elif args.command == "edge":
        uvicorn.run("certmesh.edge_sim:app", host=args.host, port=args.port, access_log=False)
    elif args.command == "worker":
        asyncio.run(with_platform(worker.main))
    elif args.command == "migrate":
        asyncio.run(with_platform(lambda p: asyncio.sleep(0)))
    else:
        async def fill_database(p: Platform) -> None:
            added = await seed.seed(p, args.certificates, args.nodes)
            print("Seeded." if added else "Already seeded, nothing changed.")

        asyncio.run(with_platform(fill_database))


if __name__ == "__main__":
    main()
