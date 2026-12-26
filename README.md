# Dellivery NDR recovery desk

[Software requirements](SOFTWARE_REQUIREMENTS.md) govern the build. [Discovery](docs/discovery.md) records the client workflow and success criteria.

## Submission

[Hosted demo](https://winster-relay.onrender.com/) · [Architecture](ARCHITECTURE.md) · [Walkthrough](docs/walkthrough.md) · [Environment template](.env.example)

| Feature | Status |
| --- | --- |
| Sandbox intake and write-back | Implemented. The hosted address test confirmed the update in the desk timeline and the sandbox shipment. |
| Multilingual chat and ops desk | Implemented, including takeover, one inbox reminder, and outcome metrics. |
| Pincode serviceability and Hindi or Tamil script | Implemented. |
| Gemini-assisted confirmation | Deployed. The live provider smoke request timed out. Menus use local confirmation. |
| Outbound voice, external contact evidence, verified delivery | Outside the current web-chat pilot. |

For the local test login, use **Fatima** and the password you set in `.env`. Hosted operator credentials are distributed privately. Customers use a shipment-specific chat link.

### What we built

```text
Winster Relay helps customers recover failed COD deliveries through multilingual chat, with confirmed updates written back to Dellivery’s TMS.
FastAPI, PostgreSQL and React power the chat, write-back queue and ops desk. Gemini can interpret eligible typed confirmations.
Next, we’d connect an outbound channel and measure completed deliveries against a comparable manual cohort.
```

### AI usage log

- Used Codex to review the brief, draft requirements, implement and review code, add regression tests, and verify the deployment.
- The app can use Gemini at runtime to interpret eligible confirmation replies. Address parsing, authorization, consent checks and TMS writes run in the application.

## Run the browser walkthrough

With Docker Compose, copy `.env.example` to `.env` and edit the local placeholders. Then start the simulator and a dedicated PostgreSQL 16 instance:

```sh
docker compose up --build
```

Open `http://127.0.0.1:8765/` and sign in as `Fatima` with the configured password. Keep the same demo secret across restarts so the stored transcripts remain readable. Set `WINSTER_PORT` if the local port is occupied. Follow the [walkthrough script](docs/walkthrough.md) for the browser demo, wrong-reschedule role-play, and rollout measurements.

Use the [chat test cases](docs/chat-test-cases.md) to check language changes, texting shorthand, consent, and the shipment timeline.

## Checkpoint 1 — TMS transport

The transport retries throttled or transient reads within a deadline. Every attempt reserves capacity through PostgreSQL. Writes carry the same idempotency key and body on replay. If a response is lost and the replay window is unknown or expired, the transport reports that the outcome needs reconciliation. Pagination follows adapter-provided cursors and detects cycles.

The mock TMS tests cover a write committed before its response was dropped. The PostgreSQL test verifies that concurrent connections share the 30-request limit, that background work uses at most 10 slots, and that reservations expire after one minute. The replacement sandbox uses Bearer authentication and accepts a stable idempotency header. Live verification booked one synthetic shipment after the first successful write response was deliberately dropped. A separate live check replayed the same key after 31 seconds and still found one booking. The adapter bounds replay to 30 seconds. The sandbox documentation does not specify a retention period for idempotency keys.

## Checkpoint 2 — Durable write-back

The action store accepts a confirmed payload inside the caller's database transaction. It encrypts the payload, assigns a stable idempotency key, and records each dispatch transition in an append-only event table. Overlapping workers claim different jobs, and an expired worker claim cannot overwrite a newer result. A restarted worker can replay a job within a verified window or mark it for reconciliation. The pilot uses a 45-second lease for at most 30 seconds of adapter work.

The write-back worker rechecks ownership, STOP and shipment eligibility before sending an action. The deployment needs a persistent payload encryption key shared by all workers.

## Checkpoint 3 — NDR intake

The intake scanner commits each feed page to PostgreSQL. Stable cursors can resume from the last committed page. Feeds without verified cursor stability start each scan at the first page and rely on durable deduplication. Historical backfills are marked at intake. Shipment and incident identities are tenant-scoped and customer context is encrypted.

The newest attempt controls shipment write eligibility. A later NDR cancels an unsent action from an earlier incident when the worker checks it. An expired claim that may already have reached the TMS goes to reconciliation. Tied latest incidents are held for review until a newer attempt establishes a current incident. Consent writes remain eligible across supersession.

The local verification imported 2,000 records from the pilot pack and added zero duplicates when it replayed all 40 pages. Operational polling can open chats from the normalized feed after a complete scan. A failed page leaves intake records available for retry, and a newer active attempt takes precedence before a chat opens. Sandbox mode polls open NDRs when an explicit operational cutoff is configured.

## Checkpoint 4 — Evaluator conversations

The FastAPI app factory exposes both evaluator routes when `ENABLE_EVAL_HOOKS=true`. It takes a gateway dependency so the tests can run through the real API, PostgreSQL, and write-back worker using a simulated TMS. In sandbox mode, the evaluator uses the key supplied on each start request. Use separate operational and evaluator tenants.

This slice supports a confirmed re-attempt in English, Hinglish, Hindi, and Tamil. Changing the day or slot requires a fresh confirmation. After STOP the tenant stops sending messages to that contact across incidents and queues one opt-out write. Credentials and transcripts are encrypted.

## Checkpoint 5 — Address, prepaid and return outcomes

Address correction collects a house or flat identifier, locality, landmark, and six-digit pincode. It checks serviceability through the gateway before asking for confirmation and again before write-back. A late check can only update the proposal revision that requested it. Prepaid requests and returns require explicit confirmation. The prepaid receipt confirms that the link request was accepted and makes no payment claim.

Live evaluator probes verified serviceability, address correction, prepaid, return, opt-out, and re-attempt. The adapter checks the current NDR and shipment status before the first shipment mutation. For address writes the adapter carries forward the shipment’s city.

## Checkpoint 6 — Desk and follow-up backend

The optional desk API offers authenticated filters, shipment timelines, takeover, and operator replies. A taken-over conversation keeps incoming messages visible to the desk and blocks automated writes before transmission. STOP also blocks operator replies. Operator sessions use an HttpOnly cookie and CSRF validation for mutations.

The follow-up sweep can create one inbox reminder after two hours without a reply and route unresolved conversations to the desk after 24 hours of inactivity. It skips opted-out, historical, superseded, and evaluator cases. Evaluator and operational conversations require separate TMS keys. Resolved cases remain available for review, and desk mutations are blocked. Desk metrics cover operational conversations with an opener. Chats opened counts successful authenticated views of a private chat, once per incident. The opener marks the chat ready. Outbound contact is unavailable without dispatch evidence. Resolved counts cases with a TMS-acknowledged outcome, and the rescue action rate counts acknowledged rebooking, address correction and prepaid requests as a share of chats ready. Median resolution runs from the failed attempt to the TMS acknowledgement. Verified delivery requires a downstream shipment outcome.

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

Open `http://127.0.0.1:8765/` and sign in as `Fatima` with the configured demo password. In the unreachable case, open its chat link, suggest tomorrow morning, change to afternoon, then confirm. The desk timeline shows one acknowledged booking after two send authorizations. The simulator makes no real shipment or messaging calls. The hosted desk is available on [Render](https://winster-relay.onrender.com/). The pilot opens customer chats through private links. Automated external invitations are a rollout dependency.

The chat accepts natural scheduling replies such as `parso 9am`, `23 ko`, and `nhi 9am ki kijiye`. It keeps the agreed date during a time correction and asks for confirmation of the resulting delivery window. Exact arrival times are unavailable. A handed-off chat shows that it is waiting for the desk.

A customer can switch languages during the same chat. For example, replying in English with `hey could just send it day after tomorow..` after a Hinglish opener carries the requested date into an English reply that asks for the missing delivery window.

## Checkpoint 8 — Pilot evaluation

The [public pilot pack](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797841775583-dellivery_pack_v1.1.zip) can be replayed through the evaluator against a simulated TMS. The suite checks structured fields, TMS writes, and customer receipts. Silence, abuse, off-topic requests, and financial demands are scored against their expected handling. STOP is scored against the kickoff policy of immediate silence and an opt-out write.

```sh
DELLIVERY_TEST_DATABASE_URL=postgresql://localhost/dellivery_test \
uv run --locked python -m dellivery.eval /path/to/dellivery_pack_v1.1.zip
```

The scorer emits aggregate JSON and deletes its temporary test schema. It reports the complete public regression and a deterministic template partition. Public examples informed development. Add `--allocated-cost-inr` to calculate cost per accepted recovery action. Cost per verified rescue requires actual delivery evidence.

GitHub Actions runs the PostgreSQL suite and the production React build on pushes and pull requests. The Compose service is a local demo. Use the sandbox deployment settings below to connect the live TMS.

## Checkpoint 9 — Local load check

The benchmark sends 40 concurrent desk reads and 20 concurrent local customer turns during a 2,000-event backfill. It uses the same bounded PostgreSQL connection pool as the browser demo.

```sh
DELLIVERY_TEST_DATABASE_URL=postgresql://localhost/dellivery_test \
uv run --locked python -m dellivery.benchmark /path/to/dellivery_pack_v1.1.zip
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


## Run against the Dellivery sandbox

The sandbox contract is served at [the replacement sandbox URL](https://d2fx6o52qv8n2b.cloudfront.net/). Create an operational tenant there and store its API key in your environment or hosting secret store.

Deploy the Dockerfile with a dedicated PostgreSQL database and HTTPS. Configure:

| Environment variable | Purpose |
| --- | --- |
| `WINSTER_SANDBOX_API_KEY` | Operational tenant key. Enables the sandbox gateway. |
| `WINSTER_DEMO_DATABASE_URL` | Dedicated PostgreSQL connection string for the deployment. The app applies migrations at startup. |
| `WINSTER_DEMO_SECRET` | Stable secret of at least 32 bytes for database encryption and tenant identities. |
| `WINSTER_DEMO_OPERATOR` | Operator login name. Defaults to Fatima. |
| `WINSTER_DEMO_PASSWORD` | Password for the configured operator. |
| `WINSTER_NDR_SINCE` | Optional ISO timestamp with timezone. Enables polling and limits automatic conversations to eligible NDR attempts on or after this cutoff. |
| `ENABLE_EVAL_HOOKS` | Set to `true` on the authorized evaluator deployment. Start requests supply a separate sandbox key. |

The Dockerfile serves port 8765. Live operator cookies require HTTPS. The browser demo defaults to the simulator when the sandbox key is absent. Use a separate database when switching to the sandbox so test and operational state stay isolated.

### Optional model-assisted confirmations

Set `GEMINI_API_KEY` or `gemini_api_key` in the service environment to use Gemini.
`WINSTER_GEMINI_MODEL` defaults to `gemini-3.5-flash-lite`. If no Gemini key is
configured, `OPENAI_API_KEY` enables OpenAI and `WINSTER_OPENAI_MODEL` overrides its model.
The model interprets eligible short typed replies while a delivery window or corrected address awaits confirmation. The request contains approved conversational words and a fixed classification prompt. Menu selections run locally. The service checks the current proposal and consent again after inference.
Shipment details, chat history, addresses and credentials stay local.

The model returns a confirmation or unclear decision. Scheduling, consent
priority, eligibility, external writes and reply text still use the existing
rules. A missing key, timeout, or invalid response leaves the local handling
in place. API usage is subject to the selected provider project's quota and billing.
