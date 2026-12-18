# Quorum-based replication in a distributed key-value store

Three FastAPI replicas hold versioned values in memory. A single coordinator sends each operation to all three over HTTP. Tune the number of replies needed per request to reproduce the Dynamo-inspired quorum experiments in this repository.

## Start the cluster

Requires Python 3.11+ and Docker Compose v2. Run these commands from the repository root.

```sh
docker compose build
docker compose up -d --no-build
python -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-analysis.txt
python -m tests.smoke
```

On a network that requires a custom certificate authority, pass your CA bundle to the build with `docker build --secret id=pip_cert,src=/path/to/ca-bundle.pem -t quorum-store:local .`.

## Use the API

The coordinator listens on localhost port 8100. Each replica exposes its own API on ports 8101–8103. Swagger documentation is available at `http://127.0.0.1:8100/docs`.

```sh
curl -sS -X PUT 'http://127.0.0.1:8100/kv/color?w=2' \
  -H 'Content-Type: application/json' -d '{"value":"teal"}'
curl -sS 'http://127.0.0.1:8100/kv/color?r=2'
```

Both responses include `value` and `version`. Values can be any JSON value. Use URL-safe keys such as `item-42`. Read and write quorum sizes range from 1 to 3, both defaulting to 2. A missing key returns `{"value":null,"version":0}`; a stored JSON null carries a positive version. An unreachable quorum returns HTTP 503. The coordinator applies a three-second deadline per replica request and can fail immediately once too few candidates remain. An error can leave a write on a subset of replicas.

Use a replica's `PUT /admin/mode` endpoint to select `normal`, `down`, `slow`, or `write-lag`. Send `slow_ms` or `write_lag_ms` to override the defaults of 200 and 1,000 ms. The application preserves its data during mode changes. Delay settings are captured when a replica receives an operation. The coordinator continues sending in-flight writes after a quorum returns, and `POST /admin/drain` waits for the currently outstanding writes. The admin endpoints are intended for this local experiment.

```sh
curl -sS -X PUT 'http://127.0.0.1:8103/admin/mode' \
  -H 'Content-Type: application/json' -d '{"mode":"down"}'
curl -sS -X PUT 'http://127.0.0.1:8103/admin/mode' \
  -H 'Content-Type: application/json' -d '{"mode":"normal"}'
```

Restart the coordinator and all replicas together to clear data and version counters. The coordinator has one worker and keeps its counters in memory. A coordinator-only restart can leave counters behind replica versions. A network timeout does not guarantee the receiving process abandoned the operation. This demonstration uses strict quorums and omits read repair, retries, storage durability, membership changes, and Dynamo's other replication mechanisms.

## Reproduce the evaluation

Use a dedicated cluster because the benchmark restarts all Compose services. Use a fresh results folder to preserve the supplied measurements. Run the commands sequentially when sharing one cluster.

```sh
python -m quorum.experiment performance --output reproduced
python -m quorum.experiment consistency --lag-ms 200 --output reproduced
python -m quorum.analyze --results reproduced
```

The performance runner runs 48 workloads of 1,000 requests each. The controlled runner executes 200 trials per configuration. Its default lag is 1,000 ms, which takes over 13 minutes for all 800 trials. The included results used 200 ms. To resume the controlled suite, repeat its command with the same options and add `--resume`. Raw rows, pooled summaries, per-repetition summaries, settings, and charts live in `results/`. The analyses use successful reads as the stale-rate denominator. Latency percentiles include all attempts. The recovery phase changes mode after 500 completed requests and a drain of outstanding writes.

## Run the demo

With the cluster idle, run `python -m quorum.demo`. It shows the read and write status for all four configurations with one node down, then slows the two current replicas to make the low-quorum stale read repeatable. The majority read waits for a current replica and returns version 2. The demo restores normal modes on exit.

Shut down the local cluster with `docker compose down`.
