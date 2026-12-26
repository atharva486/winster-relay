# Winster Relay architecture

```mermaid
flowchart LR
    TMS[Dellivery sandbox] -->|Paginated NDR polling| APP[FastAPI conversation service]
    Customer -->|Private web chat| APP
    Operator -->|Authenticated React desk| APP
    Evaluator -->|Flagged evaluation routes| APP
    APP -->|Intake, consent, proposals, messages| DB[(PostgreSQL)]
    APP -->|Filtered confirmation reply| Gemini[Optional Gemini]
    APP -->|Confirmed action| DB
    DB -->|Claim persisted outbox action| Worker[Write-back worker]
    Worker -->|Idempotent outcome| TMS
    Worker -->|Attempts and acknowledgement| DB
```

## Data model

| Records | Purpose |
| --- | --- |
| `conversation_tenants`, `ndr_shipments`, `ndr_incidents` | Tenant-scoped shipment identity, incident history, current attempt, and encrypted shipment context. |
| `conversations`, `conversation_messages`, `contact_preferences` | Proposal revisions, encrypted transcript, ownership, chat-open time, and tenant-wide contact suppression. |
| `customer_chat_links`, `customer_chat_turns`, `desk_sessions` | Expiring link and session digests, browser turn deduplication, and operator access. |
| `tms_actions`, `tms_action_events`, `desk_requests` | Encrypted pending writes, stable idempotency keys, dispatch history, and human review. |

## Decisions and trade-offs

- **Polling and PostgreSQL.** Polling recovers missed feed notifications. The limiter shares the sandbox quota across workers. Keeping intake and the outbox in PostgreSQL supports durable retries without a separate broker.
- **Confirmation and write-back.** A proposed change requires fresh consent. The worker checks the incident, ownership, and opt-out state before sending. Retries reuse the same body and idempotency key. An uncertain write beyond the replay window moves to reconciliation.
- **Language and privacy.** Menus and address extraction run locally. Gemini can classify a filtered confirmation while database locks are released. The service revalidates the proposal after inference. Shipment data stays out of the model request.
- **Pilot delivery channel and metrics.** A private web inbox supports testing without messaging-provider onboarding. The desk measures chat opens and accepted recovery actions. Outbound dispatch and verified final delivery require evidence from their respective systems.

## Evaluator contract

Set `ENABLE_EVAL_HOOKS=true` on the sandbox deployment.

| Endpoint | Request | Response |
| --- | --- | --- |
| `POST /api/eval/conversations` | `{"awb","tms_api_key"}` | `{"conversation_id","messages":[{"text"}]}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text"}` | `{"messages":[{"text"}]}` |

See [requirements](SOFTWARE_REQUIREMENTS.md) and [verification](README.md).
