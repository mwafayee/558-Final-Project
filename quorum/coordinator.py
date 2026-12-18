import asyncio
import os
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Query

from .models import Entry, Value

REPLICAS = os.getenv(
    "REPLICAS", "http://127.0.0.1:8101,http://127.0.0.1:8102,http://127.0.0.1:8103"
).split(",")
TIMEOUT = float(os.getenv("REPLICA_TIMEOUT", "3"))
Quorum = Annotated[int, Query(ge=1, le=3)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    if len(REPLICAS) != 3 or len(set(REPLICAS)) != 3 or TIMEOUT <= 0:
        raise ValueError("Configure three distinct replica URLs and a positive timeout")
    app.state.versions = defaultdict(int)
    app.state.pending = set()
    async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT) as client:
        app.state.client = client
        try:
            yield
        finally:
            await asyncio.gather(*app.state.pending, return_exceptions=True)


app = FastAPI(title="Quorum coordinator", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"ready": True}


@app.post("/admin/drain")
async def drain():
    await asyncio.gather(*app.state.pending)
    return {"pending": len(app.state.pending)}


async def contact(url: str, method: str, payload: Entry | None):
    try:
        async with asyncio.timeout(TIMEOUT):
            response = await app.state.client.request(
                method, url, **({"json": payload.model_dump()} if payload else {})
            )
            response.raise_for_status()
            entry = Entry.model_validate(response.json())
            if payload and entry.version != payload.version:
                return None
            return entry
    except (httpx.HTTPError, TimeoutError, ValueError):
        return None


async def collect(key: str, quorum: int, method: Literal["GET", "PUT"], payload=None):
    tasks = [
        asyncio.create_task(contact(f"{url}/kv/{quote(key, safe='')}", method, payload))
        for url in REPLICAS
    ]
    if method == "PUT":
        for task in tasks:
            app.state.pending.add(task)
            task.add_done_callback(app.state.pending.discard)
    received = []
    remaining = len(tasks)
    try:
        for task in asyncio.as_completed(tasks):
            entry = await task
            remaining -= 1
            if entry is not None:
                received.append(entry)
                if len(received) == quorum:
                    return max(received, key=lambda record: record.version)
            if len(received) + remaining < quorum:
                break
        raise HTTPException(503, f"Could not reach quorum of {quorum}")
    finally:
        if method == "GET":
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


@app.get("/kv/{key:path}", response_model=Entry)
async def read(key: str, r: Quorum = 2):
    return await collect(key, r, "GET")


@app.put("/kv/{key:path}", response_model=Entry)
async def write(key: str, value: Value, w: Quorum = 2):
    # A single worker assigns versions without suspending between increment and use.
    app.state.versions[key] += 1
    entry = Entry(value=value.value, version=app.state.versions[key])
    return await collect(key, w, "PUT", entry)
