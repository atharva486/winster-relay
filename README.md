# Dellivery NDR recovery desk

[Software requirements](SOFTWARE_REQUIREMENTS.md) govern the build. [Discovery](docs/discovery.md) records the client workflow and success criteria.

## Run the browser walkthrough

With Docker Compose, start the local simulator and a dedicated PostgreSQL 16 instance:

```sh
WINSTER_DEMO_PASSWORD=local-walkthrough \
WINSTER_DEMO_SECRET=replace-with-a-stable-local-secret-of-at-least-32-bytes \
docker compose up --build
```

Open `http://127.0.0.1:8765/` and sign in as `Fatima` with the configured password. Keep the same demo secret across restarts so the stored transcripts remain readable. Set `WINSTER_PORT` if the local port is occupied. Follow the [walkthrough script](docs/walkthrough.md) for the browser demo, wrong-reschedule role-play, and rollout measurements.

Use the [chat test cases](docs/chat-test-cases.md) to check language changes, texting shorthand, consent, and the shipment timeline.

## Checkpoint 1 — TMS transport

The transport retries throttled or transient reads within a deadline. Every attempt reserves capacity through PostgreSQL. Writes carry the same idempotency key and body on replay. If a response is lost and the replay window is unknown or expired, the transport reports that the outcome needs reconciliation. Pagination follows adapter-provided cursors and detects cycles.

The mock TMS tests cover a write committed before its response was dropped. The PostgreSQL test verifies that concurrent connections share the 30-request limit, that background work uses at most 10 slots, and that reservations expire after one minute. On 22 December 2026, authoritative DNS returned no A, AAAA, or CNAME record for the supplied sandbox hostname. The cached pilot pack does not include the wire contract. Live routes, authentication, and the replay horizon are pending a reachable sandbox or an official contract.

## Checkpoint 2 — Durable write-back

The action store accepts a confirmed payload inside the caller's database transaction. It encrypts the payload, assigns a stable idempotency key, and records each dispatch transition in an append-only event table. Overlapping workers claim different jobs, and an expired worker claim cannot overwrite a newer result. A restarted worker can replay a job within a verified window or mark it for reconciliation. The pilot uses a 45-second lease for at most 30 seconds of adapter work.

The worker is exercised through tests with a simulated TMS. Before enabling it in the app, connect the confirmation and eligibility checks for ownership, STOP, and terminal shipments. The deployment needs a persistent payload encryption key shared by all workers.

## Checkpoint 3 — NDR intake

The intake scanner commits each feed page to PostgreSQL. Stable cursors can resume from the last committed page. Feeds without verified cursor stability start each scan at the first page and rely on durable deduplication. Historical backfills are marked at intake. Shipment and incident identities are tenant-scoped and customer context is encrypted.

The newest attempt controls shipment write eligibility. A later NDR cancels an unsent action from an earlier incident when the worker checks it. An expired claim that may already have reached the TMS goes to reconciliation. Tied latest incidents are held for review until a newer attempt establishes a current incident. Consent writes remain eligible across supersession.

The local verification imported 2,000 records from the pilot pack and added zero duplicates when it replayed all 40 pages. Operational polling can open chats from the normalized feed after a complete scan. A failed page leaves intake records available for retry, and a newer active attempt takes precedence before a chat opens. The live feed adapter and periodic scheduler still need to be connected.

## Checkpoint 4 — Evaluator conversations

The FastAPI app factory exposes both evaluator routes when `ENABLE_EVAL_HOOKS=true`. It takes a gateway dependency so the tests can run through the real API, PostgreSQL, and write-back worker using a simulated TMS. Keep the flag disabled until a deployment has a verified live gateway.

This slice supports a confirmed re-attempt in English, Hinglish, Hindi, and Tamil. Changing the day or slot requires a fresh confirmation. After STOP the tenant stops sending messages to that contact across incidents and queues one opt-out write. Credentials and transcripts are encrypted.

## Checkpoint 5 — Address, prepaid and return outcomes

Address correction collects a house or flat identifier, locality, landmark, and six-digit pincode. It checks serviceability through the gateway before asking for confirmation and again before write-back. A late check can only update the proposal revision that requested it. Prepaid requests and returns require explicit confirmation. The prepaid receipt confirms that the link request was accepted and makes no payment claim.

The live serviceability and write endpoints still need verification.

## Checkpoint 6 — Desk and follow-up backend

The optional desk API offers authenticated filters, shipment timelines, takeover, and operator replies. A taken-over conversation keeps incoming messages visible to the desk and blocks automated writes before transmission. STOP also blocks operator replies. Operator sessions use an HttpOnly cookie and CSRF validation for mutations.

The follow-up sweep can create one inbox reminder after two hours without a reply and route unresolved conversations to the desk after 24 hours of inactivity. It skips opted-out, historical, superseded, and evaluator cases. Evaluator and operational conversations require separate TMS keys. Resolved cases remain available for review, and desk mutations are blocked. Desk metrics cover the operational conversation cohort and report outbound contact and verified rescue as unavailable without delivery evidence.

## Checkpoint 7 — Browser walkthrough

The React desk displays the queue, metrics, conversation, and shipment timeline. Open a case, choose **Chat link**, and follow the private link into a mobile customer inbox. Issuing another link replaces the previous one. Browser turns carry a request ID so reconnects do not repeat the customer turn or booking. The local demo starts a follow-up worker and uses a persistent simulated TMS, which drops the first response to each accepted re-attempt.

Use a disposable PostgreSQL 16 database and Node 22.12 or later:

```sh
npm --prefix frontend ci
npm --prefix frontend run build
uv sync --locked
WINSTER_DEMO_DATABASE_URL=postgresql://localhost/winster_demo \
WINSTER_DEMO_PASSWORD=local-walkthrough \
WINSTER_DEMO_SECRET=replace-with-a-stable-local-secret-of-at-least-32-bytes \
uv run --locked python -m dellivery.demo
```

Open `http://127.0.0.1:8765/` and sign in as `Fatima` with the configured demo password. In the unreachable case, open its chat link, suggest tomorrow morning, change to afternoon, then confirm. The desk timeline shows one acknowledged booking after two send authorizations. The simulator makes no real shipment or messaging calls. External invitations, live TMS access, and public hosting remain pending.

The chat accepts natural scheduling replies such as `parso 9am`, `23 ko`, and `nhi 9am ki kijiye`. It keeps the agreed date during a time correction and asks for confirmation of the resulting delivery window. Exact arrival times are unavailable. A handed-off chat shows that it is waiting for the desk.

A customer can switch languages during the same chat. For example, replying in English with `hey could just send it day after tomorow..` after a Hinglish opener carries the requested date into an English reply that asks for the missing delivery window.

## Checkpoint 8 — Pilot evaluation

The [public pilot pack](https://github.com/neeraj0786/aiopen-r2-datasets/releases/tag/dellivery-v1) can be replayed through the evaluator against a simulated TMS. The suite checks structured fields, TMS writes, and customer receipts. Silence, abuse, off-topic requests, and financial demands are scored against their expected handling. STOP is scored against the kickoff policy of immediate silence and an opt-out write.

```sh
DELLIVERY_TEST_DATABASE_URL=postgresql://localhost/dellivery_test \
uv run --locked python -m dellivery.eval /path/to/dellivery_pack_v1.zip
```

The scorer emits aggregate JSON and deletes its temporary test schema. It reports the complete public regression and a deterministic template partition. Public examples informed development. Add `--allocated-cost-inr` to calculate cost per accepted recovery action. Cost per verified rescue requires actual delivery evidence.

GitHub Actions runs the PostgreSQL suite and the production React build on pushes and pull requests. The Compose service is a local demo. Live routing and hosting require the sandbox checks listed in the walkthrough.

## Checkpoint 9 — Local load check

The benchmark sends 40 concurrent desk reads and 20 concurrent local customer turns during a 2,000-event backfill. It uses the same bounded PostgreSQL connection pool as the browser demo.

```sh
DELLIVERY_TEST_DATABASE_URL=postgresql://localhost/dellivery_test \
uv run --locked python -m dellivery.benchmark /path/to/dellivery_pack_v1.zip
```

The recorded local run completed all 60 requests and imported all 2,000 events. Desk p95 was 225 ms and local-turn p95 was 358 ms. The run used ASGI transport and a simulated feed. Live TMS latency, throttling, and production capacity need separate measurement.

## Checkpoint 10 — Brand policies

Pass `WINSTER_BRAND_POLICIES` as JSON keyed by brand name. For example, `{"Monsoon Goods":{"tone":"concise","actions":["address_update","reattempt"],"languages":["ta","en"]}}` enables concise outreach, address correction, and re-attempts in Tamil and English for that brand. Default policy supports all four scripts and all delivery actions. The service rechecks each brand's policy before a write. STOP always takes priority.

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

To see the evaluator slice in isolation with the test database set, run `uv run --locked pytest -q tests/test_eval.py`.
