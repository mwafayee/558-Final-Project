"""Demonstrate one-node failure and a controlled stale read on a running cluster."""
import argparse
import asyncio
import time

import httpx

from .experiment import CONFIGS, Cluster


async def demo(port):
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        cluster = Cluster(client, port)
        await cluster.ready()
        prefix = f"demo-{time.time_ns()}"
        try:
            for i in range(3):
                await cluster.mode(i, "normal")
            print("One replica down")
            for name, (r, w) in CONFIGS.items():
                key = f"{prefix}-outage-{name}"
                await cluster.mode(2, "normal")
                (await cluster.put(key, 3, "seed")).raise_for_status()
                await cluster.mode(2, "down")
                write = await cluster.put(key, w, "outage")
                read = await cluster.get(key, r)
                await cluster.drain()
                print(f"  {name:15} (R={r}, W={w})   write HTTP {write.status_code}, read HTTP {read.status_code}")
                assert write.status_code == (200 if w < 3 else 503)
                assert read.status_code == (200 if r < 3 else 503)

            print("\nWrite lag with slower reads on the two current replicas")
            for name in ("low", "majority"):
                r, w = CONFIGS[name]
                for i in range(3):
                    await cluster.mode(i, "normal")
                key = f"{prefix}-lag-{name}"
                (await cluster.put(key, 3, "old")).raise_for_status()
                await cluster.mode(0, "write-lag", write_lag_ms=1500)
                for i in (1, 2):
                    await cluster.mode(i, "slow", slow_ms=150)
                written = (await cluster.put(key, w, "new")).raise_for_status().json()["version"]
                observed = (await cluster.get(key, r)).raise_for_status().json()["version"]
                print(f"  {name:15} acknowledged v{written}, read v{observed}")
                assert observed == (1 if r == 1 else 2)
                await cluster.drain()
        finally:
            for i in range(3):
                await cluster.mode(i, "normal")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8100)
    asyncio.run(demo(parser.parse_args().port))
