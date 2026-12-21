# NDR recovery desk · proposed software specification

## Friday acceptance journey

A Tamil-speaking customer with an address issue opens a private chat. The agent obtains the missing house number, landmark and pincode, rejects an unserviceable pin and summarizes the corrected address. On confirmation the TMS accepts one update. Even if the response disappears, the desk sees the eventual result and the customer gets a truthful receipt. A second shipment demonstrates takeover while a reminder is due. A third demonstrates STOP across a subsequent NDR.

## Components and contracts

Use one FastAPI application, a background worker, PostgreSQL, and a mobile web chat with an authenticated browser desk. Poll the paginated NDR feed, persist before outreach, run each inbound turn through the same policy service, commit approved actions through an outbox, and expose the timeline to the desk. Use database jobs with leases and recovery after worker restart. A separate broker adds deployment work without a demonstrated pilot need.

Tenant-scoped records cover incidents (unique tenant + NDR ID), shipments, consent/suppression, conversations, messages, versioned proposals, actions, jobs and append-only timeline entries. Scope credentials, lookups, limiter buckets and conversation access to the tenant. Use opaque signed customer links. Encrypt necessary private fields and tenant credentials, restrict desk access, disable raw request-body tracing and redact error reports. Keep raw datasets, keys and customer transcripts out of Git.

Exact evaluator interface, behind an explicit deployment flag:

- POST /api/eval/conversations with {"awb":"…","tms_api_key":"…"} reads that tenant’s shipment and NDR from the sandbox and returns {"conversation_id":"…","messages":[{"text":"…"}]}. Reuse the active incident on duplicate starts. Return a clear error for missing or ambiguous incidents.
- POST /api/eval/conversations/{id}/messages with {"text":"…"} serializes the turn, runs any required write and returns {"messages":[{"text":"…"}]} after acting. Suppression returns an empty array. A pending or failed action must never yield a success receipt. Repeated confirmations resolve against the same proposal.

## Conversation policy

Start in preferred language. Follow the customer's latest clear language preference, including Roman Hinglish, Devanagari Hindi and Tamil script. Collect one missing detail per turn where possible. Accept explicit requests that change the initial route. An NDR reason selects an opener, never authorizes a write.

| Initial evidence | Agent behavior | Commit condition |
|---|---|---|
| Unreachable or future delivery | Ask for day and morning, afternoon or evening. Interpret relative dates in Asia/Kolkata. | Summarize an absolute date and slot. Check today through day +3 inclusive, exclude Sunday, reject elapsed slots and revalidate at commit. |
| Address or landmark issue | Collect house/line, landmark and six-digit pin. Query TMS serviceability. Ask for correction on rejection and preserve valid fields. | Customer confirms the summarized correction and serviceability is verified. |
| COD not ready | Ask if customer wants the TMS prepaid link or prefers a valid re-attempt. | Explicit prepaid consent. Report link initiation only after acceptance. Never collect payment credentials or mark paid. |
| Refused or never ordered | Ask once, neutrally, whether the customer wants the parcel returned. | Clear, confirmed refusal authorizes RTO. A courier remark alone does not. |
| STOP | Immediately suppress contact for the customer within the tenant, cancel outbound jobs, persist opt-out action. | Synchronize the opt-out endpoint even after restart. Send no acknowledgement or reminder. |
| Abuse, off-topic, financial demand | Close politely on abuse, redirect off-topic once, decline promises of refund, discount or free delivery in approved wording. | No shipment mutation from these signals. Offer desk help for unresolved ambiguity. |
| Silence | Proposed reminder at two hours, handoff at 24 hours. Both delays configurable and evaluated with a fake clock. | One durable reminder per incident, conditional on no reply, current ownership, open status and consent. |

States progress from contacted to collecting, awaiting confirmation, committing and resolved. Side exits are suppressed, closed or human-owned. Editing any proposed detail invalidates prior confirmation. Unclear yes/no, conflicting instructions or unsupported actions trigger clarification or handoff. Terminal cases ignore stale confirmations. Before dispatch, check for superseding incidents, terminal shipment status and ownership. During an in-flight write, show reconciliation in progress and prevent competing desk actions.

Use an interchangeable structured intent extractor plus deterministic validation and localized messages. The model may classify, never call the TMS. Keep raw free text local. Extract sensitive values locally into typed slots and pass only allowlisted nonidentifying features to hosted inference. If redaction or extraction is uncertain, clarify locally or hand off. Test phone, address, names, AWBs and keys embedded in unexpected text. Per-brand config controls allowed actions, tone and supported language fallback under the global safety rules.

## TMS reliability

Kickoff specifies 50 rows per page, 30 requests/minute/key and server deduplication via Idempotency-Key. The live docs hostname failed DNS resolution during discovery. Day one must probe actual routes, auth, paging, error bodies, shipment status, serviceability, replay semantics and tenant isolation on a disposable key. Capture sanitized fixtures before adapter implementation.

Use a shared rolling-minute limiter per key for every request including retries. Reserve headroom for interactive writes. Backfill all pages, checkpoint durable progress and periodically overlap or rescan with incident deduplication. Verify pagination order before selecting a watermark. Keep historical seed backfill distinct from real-time outreach SLA statistics. Retry transient network errors, 429s and 5xx with capped jitter and Retry-After when present. Surface permanent validation errors without retries.

In one DB transaction persist confirmed immutable payload, unique logical action and stable idempotency key. Every delivery of that action uses the same key and payload. Simulate server commit followed by dropped response, worker death before local commit, and concurrent confirmation. Verify exactly one remote mutation. Reconcile ambiguous responses with authoritative state/history when available. Beyond the verified deduplication horizon, freeze ambiguous actions for desk review. Exhausted retries produce an actionable queue entry. Record intent, attempt number, remote acknowledgement and customer receipt separately.

## Desk and measurement

Prioritize unresolved cases by age, with filtered views by brand, reason, language, status, owner and pending write. Selecting a shipment shows conversation beside courier event, confirmation, TMS attempts, outcome and ownership history. Takeover atomically changes owner and cancels queued bot sends. Operators can reply and submit validated actions through the same adapter. Use server-pushed or short-polled updates with an explicit last-refresh time.

Count distinct eligible incidents contacted, customers replying, confirmed resolutions and handoffs. Resolution time runs from incident to terminal handling, segmented by closure type. Show operational rescue rate as accepted recovery actions / eligible incidents. Show verified rescue separately as eventual delivered shipments / eligible shipments, and re-attempt success as delivered / completed re-attempts. RTO reporting uses a matured brand shipment cohort and the baseline denominator agreed with ops. Display unknown delivery outcomes explicitly. Record channel, model and allocated infrastructure costs in INR. Divide spend by distinct verified rescues, show pending when denominator is zero. Estimate incremental freight savings only against a comparable manual cohort.

## Delivery and verification

1. Day 1 — Confirm TMS contract, seed one tenant, trace a single incident end to end, agree metrics and desk ownership.
2. Day 2 — Implement ingestion, durable actions and recovery. Pass crash, duplicate, pagination and throttle tests.
3. Day 3 — Build language flows, local privacy boundary, reminders, opt-out and exact evaluator endpoints.
4. Day 4 — Ship customer chat and desk, takeover, filters and metrics. Run all 300 cases against isolated fixtures with a controlled clock. Report exact action and structured-field scores by language/reason, plus unsafe writes and failures. Keep a blind split grouped by normalized turn sequence to expose template leakage. Gold labels are scorer inputs only.
5. Day 5 — Run live sandbox smoke tests from deployed hooks, verify secrets and public-repo contents, publish deployment and reproduction instructions, run the walkthrough. Gate release on zero duplicate writes, post-STOP sends, false financial promises and PII leakage in the acceptance suite. Measure p50/p95 response and reconciliation latency under the actual sandbox limit.

The 300 gold labels include 97 re-attempt, 55 address, 31 prepaid, 26 return, 21 silence, 20 polite-close, 18 redirect, 17 no-promise and 15 opt-out cases. Add explicit tests for multilingual corrections, replay, stopped customers with new incidents, date rollover, same-AWB tenant isolation, and conflicting customer/operator turns.

For a wrong reschedule, tell the ops head which shipment instruction was accepted and what remains uncertain. Pause competing writes, compare the customer’s confirmed proposal with the submitted payload and courier state, assign one operator to coordinate correction, identify other affected cases and report when the courier instruction is verified. Add the incident as a regression test. Do not claim a reversal the TMS cannot perform.
