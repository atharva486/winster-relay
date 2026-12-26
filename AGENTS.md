# Winster Relay agent guide

Use this guide to locate the requirements before editing. Keep changes scoped to the requested feature and check its normal entry points.

## Read in this order

| Document | Use it for |
| --- | --- |
| [Challenge brief in the pilot pack](https://github.com/neeraj0786/aiopen-r2-datasets/releases/tag/dellivery-v1) and [live TMS contract](https://d2fx6o52qv8n2b.cloudfront.net/) | Submission requirements, exact evaluator hooks and supported sandbox behavior. Use the provided brief if the original release is unavailable. |
| [SOFTWARE_REQUIREMENTS.md](SOFTWARE_REQUIREMENTS.md) | Baseline for code changes. Covers architecture, policy precedence, security, persistence, metrics and verification. |
| [Workflow policies](docs/workflow-policies.md) | Proposed transitions, failure paths, and acceptance checks for the next feature. Sections 4–5 define confirmed-booking change requests. Keep conditions marked as awaiting Dellivery approval visible. |
| [Discovery](docs/discovery.md) | M1 deliverable. Users, current process, success measures, scope and risks. |
| [README](README.md) | Run commands, deployment environment variables, sandbox setup and test commands. Check the current code and deployment before relying on historical checkpoint status. |
| [Chat test cases](docs/chat-test-cases.md) | Manual regression scripts and expected timeline behavior. |
| [Walkthrough](docs/walkthrough.md) | Judge-facing demo, wrong-reschedule role-play, and week-one measurement. |
| [Earlier specification](docs/specification.md) | Background for initial design decisions. Defer to the current implementation requirements and verified contract when details differ. |

## Rules that code changes must preserve

- **M2 and M4 — TMS.** Preserve tenant isolation, pagination, per-key quota, retry backoff, and stable write payloads and keys. Unknown write outcomes stay in reconciliation. Acknowledgement is required before a success receipt. Record proposal, ownership, write attempts and outcomes in the timeline.
- **M3 — Conversation.** Keep reason-specific openers, English/Hinglish/Hindi/Tamil, one reminder, and structured confirmation for writes. Menu and typed replies share state and validation. Menus bypass Gemini. A change invalidates prior consent. Recheck IST availability, current incident, proposal revision and ownership before writes.
- **M5 — Ops.** Keep filtering, transcript and timeline access, takeover and metric definitions. A confirmed booking and a new desk request may coexist. The proposed amendment workflow must keep that request actionable without implying an automatic TMS amendment.
- **M6 — Safety.** STOP takes priority, and suppresses later outreach under the tenant’s consent record. Keep secrets and customer identifiers out of inference payloads and logs. Never promise refunds, discounts or a guaranteed arrival hour.
- **Evaluation.** Preserve exactly `POST /api/eval/conversations` with `{"awb","tms_api_key"}` and `POST /api/eval/conversations/{id}/messages` with `{"text"}`. The first returns `{"conversation_id","messages":[{"text"}]}`; the second returns `{"messages":[{"text"}]}` after processing the turn and any write-back. Keep the evaluator behind its environment flag.

## Verification before handoff

Run the affected tests and the relevant entries in the manual cases. For state or TMS changes, use PostgreSQL to check stale revisions, duplicate writes, ownership and STOP behavior as applicable. Report live sandbox and simulated results separately, along with anything unverified. Follow the user's standing independent-review requirement before pushing.
