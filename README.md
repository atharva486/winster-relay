# Dellivery NDR recovery desk

[Software requirements](SOFTWARE_REQUIREMENTS.md) govern the build. [Discovery](docs/discovery.md) records the client workflow and success criteria.

## Checkpoint 1 — TMS transport

The transport retries throttled or transient reads within a deadline. Every attempt reserves capacity through PostgreSQL. Writes carry the same idempotency key and body on replay. If a response is lost and the replay window is unknown or expired, the transport reports that the outcome needs reconciliation. Pagination follows adapter-provided cursors and detects cycles.

The mock TMS tests cover a write committed before its response was dropped. The PostgreSQL test verifies that concurrent connections share the 30-request limit, that background work uses at most 10 slots, and that reservations expire after one minute. The live sandbox hostname could not resolve on 21 December 2026. Fixtures use synthetic paths. Live routes, authentication, and the replay horizon are pending.

## Checkpoint 2 — Durable write-back

The action store accepts a confirmed payload inside the caller's database transaction. It encrypts the payload, assigns a stable idempotency key, and records each dispatch transition in an append-only event table. Overlapping workers claim different jobs, and an expired worker claim cannot overwrite a newer result. A restarted worker can replay a job within a verified window or mark it for reconciliation. The pilot uses a 45-second lease for at most 30 seconds of adapter work.

The worker is exercised through tests with a simulated TMS. Before enabling it in the app, connect the confirmation and eligibility checks for ownership, STOP, terminal shipments, and superseding incidents. The deployment needs a persistent payload encryption key shared by all workers.

## Run the checks

Use Python 3.12 and uv.

```sh
uv sync --locked
uv run --locked pytest -q
```

For the database tests, point `DELLIVERY_TEST_DATABASE_URL` at a disposable PostgreSQL 16 database whose test user can create schemas. The tests apply migrations in isolated schemas and drop those schemas afterward.

```sh
DELLIVERY_TEST_DATABASE_URL=postgresql://localhost/dellivery_test uv run --locked pytest -q
```

The next checkpoint ingests and deduplicates NDR events, then ties each incident to its conversation and write-back eligibility.
