"""Simulated edge fleet.

One process stands in for every node. Each node keeps its applied configuration in memory and
misbehaves on purpose: random failures, added latency, and nodes switched to flaky or offline.
Restarting the process wipes every node, which is a handy way to watch drift repair.
"""

import asyncio
import random
from collections import defaultdict
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .config import get_settings
from .services import checksum

app = FastAPI(title="CertMesh edge simulator", docs_url=None, redoc_url=None)
settings = get_settings()
applied: dict[str, dict[int, dict]] = defaultdict(dict)
modes: dict[str, str] = {}


class Push(BaseModel):
    version: int
    content: dict
    checksum: str


class Mode(BaseModel):
    mode: Literal["healthy", "flaky", "offline"]


async def misbehave(node: str, *, probe: bool = False) -> None:
    await asyncio.sleep(random.uniform(0.2, 1.8) * settings.edge_latency_ms / 1000)
    mode = modes.get(node, "healthy")
    if mode == "offline":
        raise HTTPException(503, "Node is offline")
    rate = 0.4 if mode == "flaky" else settings.edge_fault_rate
    if not probe and random.random() < rate:
        raise HTTPException(503, "Simulated failure")


@app.put("/nodes/{node}/configs/{config_id}")
async def push_config(node: str, config_id: int, body: Push) -> dict:
    await misbehave(node)
    if checksum(body.content) != body.checksum:
        raise HTTPException(422, "Checksum does not match the content")
    current = applied[node].get(config_id)
    # Late or repeated deliveries must never move a node backwards.
    if current is None or body.version > current["version"]:
        applied[node][config_id] = {"version": body.version, "checksum": body.checksum}
    return applied[node][config_id]


@app.get("/nodes/{node}")
async def state(node: str) -> dict:
    await misbehave(node, probe=True)
    return {"configs": applied.get(node, {})}


@app.put("/control/nodes/{node}")
async def set_mode(node: str, body: Mode) -> dict:
    modes[node] = body.mode
    return {"ok": True}


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}
