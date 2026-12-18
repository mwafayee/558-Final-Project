"""Run the proposal's benchmark and controlled trials over real HTTP."""
import argparse
import asyncio
import csv
import json
import os
import random
import subprocess
import time
from pathlib import Path

import httpx

CONFIGS = {"low": (1, 1), "majority": (2, 2), "read-optimized": (1, 3), "full": (3, 3)}
SCENARIOS = ("normal", "down", "slow", "recovery")


class Cluster:
    def __init__(self, client, port):
        self.client = client
        self.api = f"http://127.0.0.1:{port}"
        self.nodes = [f"http://127.0.0.1:{port + i}" for i in (1, 2, 3)]

    async def ready(self):
        deadline = time.monotonic() + 45
        for url in [self.api, *self.nodes]:
            while True:
                try:
                    (await self.client.get(f"{url}/health")).raise_for_status()
                    break
                except httpx.HTTPError:
                    if time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(0.1)

    async def reset(self):
        await asyncio.to_thread(
            subprocess.run, ["docker", "compose", "restart"], check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        await self.ready()

    async def mode(self, index, mode, **settings):
        response = await self.client.put(
            f"{self.nodes[index]}/admin/mode", json={"mode": mode, **settings}
        )
        response.raise_for_status()

    async def put(self, key, w, value):
        return await self.client.put(f"{self.api}/kv/{key}", params={"w": w}, json={"value": value})

    async def get(self, key, r):
        return await self.client.get(f"{self.api}/kv/{key}", params={"r": r})

    async def versions(self, key):
        responses = await asyncio.gather(*(self.client.get(f"{node}/kv/{key}") for node in self.nodes))
        return [response.raise_for_status().json()["version"] for response in responses]

    async def drain(self):
        (await self.client.post(f"{self.api}/admin/drain")).raise_for_status()


async def load_run(cluster, config, scenario, repetition, count, seed, slow_ms):
    await cluster.reset()
    r, w = CONFIGS[config]
    for client_id in range(10):
        responses = await asyncio.gather(*(
            cluster.put(f"k{client_id * 10 + offset}", 3, "seed") for offset in range(10)
        ))
        if any(response.raise_for_status().json()["version"] != 1 for response in responses):
            raise RuntimeError("Cluster must start with empty stores and counters")
    faulty = (repetition - 1) % 3
    if scenario != "normal":
        await cluster.mode(faulty, "slow" if scenario == "slow" else "down", slow_ms=slow_ms)
    latest = {f"k{i}": 1 for i in range(100)}
    rows = []

    async def worker(client_id, phase, phase_count):
        rng = random.Random(f"{seed}/{repetition}/{client_id}/{phase}")
        methods = ["read", "write"] * (phase_count // 2)
        rng.shuffle(methods)
        for index, method in enumerate(methods):
            key = f"k{client_id * 10 + rng.randrange(10)}"
            expected = latest[key]
            started = time.perf_counter()
            try:
                response = await (
                    cluster.get(key, r) if method == "read"
                    else cluster.put(key, w, f"{phase}/{client_id}/{index}")
                )
                status = response.status_code
            except httpx.TimeoutException:
                status = 0
            elapsed = (time.perf_counter() - started) * 1000
            success = status == 200
            version = response.json()["version"] if success else None
            if success and method == "write":
                latest[key] = version
            rows.append({
                "config": config, "scenario": scenario, "repeat": repetition, "phase": phase,
                "client": client_id, "request": index, "key": key, "operation": method,
                "status": status, "latency_ms": round(elapsed, 4), "version": version,
                "prior_ack_version": expected,
                "stale": int(version < expected) if success and method == "read" else None,
                "faulty_replica": faulty + 1 if scenario != "normal" else None,
            })

    async def phase(name, total):
        await asyncio.gather(*(worker(i, name, total // 10) for i in range(10)))
        await cluster.drain()

    if scenario == "recovery":
        await phase("before", count // 2)
        await cluster.mode(faulty, "normal")
        await phase("after", count // 2)
    else:
        await phase("whole", count)
    return rows


async def trial(cluster, config, index, lag_ms, prefix):
    r, w = CONFIGS[config]
    lagging = index % 3
    key = f"{prefix}-{config}-{index}"
    first = (await cluster.put(key, w, "old")).raise_for_status().json()["version"]
    if first != 1:
        raise RuntimeError("Controlled trial requires a fresh key")
    await cluster.drain()
    if await cluster.versions(key) != [1, 1, 1]:
        raise RuntimeError("All replicas must have version 1 before fault injection")
    await cluster.mode(lagging, "write-lag", write_lag_ms=lag_ms)
    try:
        ack = (await cluster.put(key, w, "new")).raise_for_status().json()["version"]
        observed = (await cluster.get(key, r)).raise_for_status().json()["version"]
    finally:
        await cluster.mode(lagging, "normal")
        await cluster.drain()
    if ack != 2 or observed not in (1, 2) or await cluster.versions(key) != [2, 2, 2]:
        raise RuntimeError("Unexpected version or lagging write did not finish")
    return {"config": config, "trial": index + 1, "lagging_replica": lagging + 1,
            "ack_version": ack, "read_version": observed, "stale": int(observed < ack)}


def append(path, rows):
    with path.open("a", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        if file.tell() == 0:
            writer.writeheader()
        writer.writerows(rows)


async def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        cluster = Cluster(client, args.port)
        await cluster.ready()
        prefix = f"trial-{time.time_ns()}"
        path = args.output / f"{args.suite}.csv"
        settings = args.output / f"{args.suite}-settings.json"
        metadata = {k: v for k, v in vars(args).items() if k not in ("output", "resume")}
        metadata.update({"python": os.sys.version.split()[0], "cpu_count": os.cpu_count()})
        completed = set()
        if args.resume:
            if json.loads(settings.read_text()) != metadata:
                raise ValueError("Resume requires the original run settings")
            with path.open(newline="") as file:
                for row in csv.DictReader(file):
                    completed.add((row["config"], int(row["trial"])))
        else:
            path.unlink(missing_ok=True)
            settings.write_text(json.dumps(metadata, indent=2) + "\n")
        if args.suite == "performance":
            for config in CONFIGS:
                for scenario in SCENARIOS:
                    for repeat in range(1, args.repeats + 1):
                        rows = await load_run(
                            cluster, config, scenario, repeat, args.requests, args.seed, args.slow_ms
                        )
                        append(path, rows)
                        print(config, scenario, repeat, flush=True)
        else:
            # The namespace is unique, but reset modes in case a prior run left a fault active.
            for index in range(3):
                await cluster.mode(index, "normal")
            for config in CONFIGS:
                for index in range(args.trials):
                    if (config, index + 1) in completed:
                        continue
                    append(path, [await trial(cluster, config, index, args.lag_ms, prefix)])
                    if (index + 1) % 25 == 0 or index + 1 == args.trials:
                        print(config, index + 1, "/", args.trials, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("performance", "consistency"))
    parser.add_argument("--output", type=Path, default=Path("results"))
    parser.add_argument("--resume", action="store_true", help="Continue controlled trials with identical settings")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--requests", type=int, default=1000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--trials", type=int, default=200)
    parser.add_argument("--slow-ms", type=int, default=200)
    parser.add_argument("--lag-ms", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    if args.resume and args.suite != "consistency":
        parser.error("--resume is supported for the consistency suite")
    if args.requests < 40 or args.requests % 40:
        parser.error("--requests must be a positive multiple of 40")
    if min(args.repeats, args.trials) < 1:
        parser.error("--repeats and --trials must be positive")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
