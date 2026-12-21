# Dellivery NDR recovery desk

[Software requirements](SOFTWARE_REQUIREMENTS.md) govern the build. [Discovery](docs/discovery.md) records the client workflow and success criteria.

## Checkpoint 1 — TMS transport

The transport retries throttled or transient reads within a deadline. Every attempt reserves capacity through PostgreSQL. Writes carry the same idempotency key and body on replay. If a response is lost and the replay window is unknown or expired, the transport reports that the outcome needs reconciliation. Pagination follows adapter-provided cursors and detects cycles.

The mock TMS tests cover a write committed before its response was dropped. The PostgreSQL test verifies that concurrent connections share the 30-request limit, that background work uses at most 10 slots, and that reservations expire after one minute. The live sandbox hostname could not resolve on 21 December 2026. Fixtures use synthetic paths. Live routes, authentication, the replay horizon, durable action storage and conversation endpoints are pending.

## Run the checks

Use Python 3.12 and uv.

```sh
uv sync --locked
uv run --locked pytest -q
```

For the database test, point `DELLIVERY_TEST_DATABASE_URL` at a disposable PostgreSQL 16 database whose test user can create schemas. The test applies the quota migration in its own schema and drops that schema afterward.

```sh
DELLIVERY_TEST_DATABASE_URL=postgresql://localhost/dellivery_test uv run --locked pytest -q
```

The next checkpoint connects confirmed actions to durable jobs. The dispatcher must persist the serialized payload, idempotency key, prior dispatch marker and safe replay deadline before sending. Restarts must use those persisted values. The transport accepts credentials only through a configured client and uses a keyed digest to share quota without storing the raw API key in the quota tables.
