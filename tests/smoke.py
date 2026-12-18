"""HTTP integration checks against an isolated running Compose cluster."""
import argparse
import asyncio
import time

import httpx

from quorum.experiment import Cluster


async def check(port):
    async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
        cluster = Cluster(client, port)
        await cluster.ready()
        key = f"smoke-{time.time_ns()}"
        missing = await cluster.get(key, 3)
        assert missing.json() == {"value": None, "version": 0}
        assert (await cluster.get(key, 4)).status_code == 422
        assert (await cluster.put(key, 0, None)).status_code == 422
        try:
            assert (await cluster.put(key, 3, {"test": True})).json()["version"] == 1
            await cluster.mode(2, "down")
            assert (await cluster.put(key, 2, "majority")).json()["version"] == 2
            await cluster.drain()
            assert (await cluster.get(key, 3)).status_code == 503
            await cluster.mode(2, "normal")
            assert await cluster.versions(key) == [2, 2, 1]
            assert (await cluster.get(key, 2)).json() == {"value": "majority", "version": 2}
            assert await cluster.versions(key) == [2, 2, 1]

            await cluster.mode(2, "write-lag", write_lag_ms=700)
            assert (await cluster.put(key, 2, "background")).json()["version"] == 3
            assert (await client.get(f"{cluster.nodes[2]}/kv/{key}")).json()["version"] == 1
            await cluster.drain()
            assert await cluster.versions(key) == [3, 3, 3]

            await cluster.mode(2, "normal")
            response = await client.put(
                f"{cluster.nodes[2]}/kv/{key}", json={"version": 2, "value": "older"}
            )
            assert response.status_code == 409
            assert await cluster.versions(key) == [3, 3, 3]

            await cluster.mode(2, "slow", slow_ms=4000)
            started = time.monotonic()
            assert (await cluster.get(key, 3)).status_code == 503
            elapsed = time.monotonic() - started
            assert 2.8 <= elapsed < 3.8, elapsed
            assert (await cluster.get(key, 2)).json()["version"] == 3
        finally:
            await cluster.mode(2, "normal")
    print("Passed: missing key, validation, recovery, quorum overlap, background writes, version ordering, timeout")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8100)
    asyncio.run(check(parser.parse_args().port))
