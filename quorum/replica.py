import asyncio
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .models import Entry

app = FastAPI(title="Quorum replica")
entries: dict[str, Entry] = {}


class Mode(BaseModel):
    mode: Literal["normal", "down", "slow", "write-lag"]
    slow_ms: int = Field(default=200, ge=0)
    write_lag_ms: int = Field(default=1000, ge=0)


mode = Mode(mode="normal")


@app.get("/health")
async def health():
    return {"ready": True}


@app.put("/admin/mode")
async def set_mode(settings: Mode):
    global mode
    mode = settings
    return mode


async def apply_fault(write: bool):
    current = mode
    if current.mode == "down":
        raise HTTPException(503, "Replica is down")
    if current.mode == "slow":
        await asyncio.sleep(current.slow_ms / 1000)
    if current.mode == "write-lag" and write:
        await asyncio.sleep(current.write_lag_ms / 1000)
    if mode.mode == "down":
        raise HTTPException(503, "Replica is down")


@app.get("/kv/{key:path}", response_model=Entry)
async def read(key: str):
    await apply_fault(write=False)
    return entries.get(key, Entry(value=None, version=0))


@app.put("/kv/{key:path}", response_model=Entry)
async def write(key: str, entry: Entry):
    await apply_fault(write=True)
    previous = entries.get(key)
    if entry.version <= (previous.version if previous else 0):
        raise HTTPException(409, "Version must increase")
    entries[key] = entry
    return entry
