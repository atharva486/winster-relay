# Winster Relay recovery workflow policies

**Status** · Requirements draft for the next implementation pass. This document builds on the [software requirements](../SOFTWARE_REQUIREMENTS.md) and the challenge brief. Proposed defaults below require Dellivery ops approval before real customer use.

## 1. References and scope

- **Dellivery contract.** The pilot handles failed COD delivery through a WhatsApp-style web chat. The sandbox accepts reattempts from today through three days ahead in IST, excluding Sundays. Confirmed actions use the documented write endpoints and stable idempotency keys. The published contract lists scheduling actions and does not describe a separate amendment or cancellation operation. [Dellivery sandbox contract](https://d2fx6o52qv8n2b.cloudfront.net/)
- **Amazon pattern.** Show the current shipment status and make self-service options depend on shipment stage. Route changes that self-service cannot handle to support. These are design references. The Dellivery cutoff below is a proposed pilot policy. [Amazon order changes](https://digprjsurvey.amazon.com/csad/help/node/GSWAYSNV7RBSTND9) · [Amazon shipment tracking](https://digprjsurvey.amazon.com/csad/help/node/GENAFPTNLHV7ZACW)
- **WhatsApp pattern.** Use short reply buttons for common actions, lists for available dates or slots, and free text when the customer needs to explain. The pilot implements this interaction in its own web chat. Actual WhatsApp transport, templates, and messaging-policy compliance belong to a separate integration. [Meta interactive message patterns](https://developers.facebook.com/docs/whatsapp/guides/interactive-messages) · [WhatsApp Business Messaging Policy](https://business.whatsapp.com/policy)

Keep the existing evaluator request and response formats. Both evaluator text and web menus use the same proposal validation and TMS write logic. Menu decisions avoid model calls. Gemini may interpret eligible, privacy-filtered free text. A timeout falls back locally. A model response of unclear asks a follow-up.

## 2. State and precedence

Track **customer consent**, **conversation ownership**, **proposal revision**, **TMS write state**, and **shipment status** independently. A case can have an acknowledged booking and an open desk request at the same time. The ops queue must expose both facts.

**Implemented status rule:** An acknowledged action with an open desk request is shown as `resolved_with_desk_request`, so the confirmed booking and the outstanding review remain visible in the actionable queue. After an acknowledged address update, prepaid request, or return, an explicit handoff enters the desk queue and allows the operator to reply. The original TMS outcome remains visible.

For each turn, check the authenticated tenant, active shipment incident, and current owner. Honor STOP before language detection, model calls, or shipment actions. Process an explicit desk request before collecting further bot details. Before enqueue and again before dispatch, verify action eligibility, proposal revision, opt-out, ownership, and shipment state. Preserve in-flight results for reconciliation.

The normal progression is **open → collecting details → awaiting confirmation → checking with Dellivery → acknowledged**. Side paths include **waiting for the desk**, **human owned**, **reconciliation required**, **superseded**, and **opted out**. A TMS acknowledgement confirms the requested action. Eventual delivery requires separate evidence.

## 3. Transition policy matrix

| From and trigger | Decision and customer experience | Required result |
| --- | --- | --- |
| New TMS NDR | Deduplicate by tenant and incident. Start only the current eligible COD attempt. Select reason-specific opener and customer language. | At most one active outreach case. Superseded and disputed incidents cannot authorize writes. |
| Customer opens chat | Display the failure reason and relevant choices. Include **Talk to delivery desk**. Show no customer data from another shipment. | Opening the link alone creates no mutation or booking. |
| Unreachable or requested another day | Offer eligible IST dates and windows. Ask AM/PM when needed. Explain that a window permits arrival throughout the slot. Decline unsupported hard arrival constraints and offer available options. | Date and slot are explicit before confirmation. No silent rounding of a hard cutoff or Sunday. |
| Cash unavailable | Offer reattempt, eligible prepaid request, or desk. Explain prepaid as a request for a TMS-issued link. | Confirm the selected action. Never collect payment credentials or claim payment succeeded. |
| Bad address or missing landmark | Collect the corrected address, landmark and postal PIN. Verify serviceability before confirmation and recheck before update. | An invalid PIN keeps the case collecting corrections. A good PIN still requires address confirmation. |
| Refused or customer says they never ordered | Offer return confirmation or desk. If they want the shipment, offer an eligible reattempt. Uncertain ownership goes to the desk. | Refusal alone creates no return write. Clear consent authorizes one RTO. |
| Proposal edited before confirmation | Replace the proposal with a new revision. Show the new value and restore the same controls. | An old button or stale confirmation cannot book the replacement. |
| Customer confirms current proposal | Show the exact date/window or action being approved. Submit once and await TMS acknowledgement. | Use one persistent idempotency key and payload per logical action. A repeated tap or reply creates no duplicate. |
| TMS reply lost or transient error | Show **Checking with Dellivery**. Retry within the verified replay bound with the same key and payload. | Reconcile uncertain results outside that bound. Hold competing changes. Give a success receipt only after authoritative acknowledgement. |
| Existing booking acknowledged, customer requests a change | Show the booked slot, proposed replacement and desk status. Create a linked desk request under the same incident. | Preserve the original booking. No automatic amendment write. Apply the triage cutoff in section 4. |
| Customer asks for a person, or uncertainty persists | Route to the desk with the reason, last action, pending details and acknowledgement state. Two consecutive unresolved bot turns trigger handoff by the existing pilot default. | Operator takeover stops new automated shipment actions and reminders. Operator sees context without asking the customer to repeat it. |
| Silence | One reminder after two hours without a reply. Route to desk after 24 hours from the opener if never answered, or 24 hours since the last customer reply in a stalled conversation. | Recheck ownership, active incident, consent, and activity before sending. Follow-up windows are pilot defaults. |
| STOP or explicit opt-out | Suppress further outreach for that tenant/customer immediately. Persist and retry the opt-out write through the existing safe path. | No automated acknowledgement after STOP. Cancel unsent work, preserve external writes already in flight for reconciliation. |
| Abuse or financial demand | Close abusive exchanges politely with the desk option where appropriate. Decline refunds, discounts, or free delivery and offer relevant delivery choices. | No financial promise or unsupported shipment mutation. |

## 4. Confirmed-booking change policy — first proposed feature

- **Before midnight IST at the start of the booked date:** record the requested replacement as a standard desk request. This is a calendar cutoff.
- **On the booked date:** record the request as a same-day dispatch review. Same-day availability for a *first* reattempt follows the sandbox rules and remains eligible when a valid slot exists.
- **After the booked date, shipment still active:** route as a missed-window review. Show the previously acknowledged slot as past and ask ops to check the current shipment state. No automatic amendment or new booking.
- **Delivered, returned, superseded, or opted out:** suppress the automatic amendment path. Preserve the terminal or suppression status for ops.
- **Uncertain original write:** create a reconciliation task first. Resolve the original write before attempting any competing change.
- **Desk record:** store original TMS-acknowledged slot, requested slot, server request timestamp in UTC (display and evaluate cutoff in IST), priority, owner, and eventual outcome. Allow one open request per tenant and incident. An identical retry returns the same request. Apply revised replacements atomically against the current request revision. A stale revision reloads the latest request before another edit. The original acknowledged slot stays visible.
- **Desk access:** make an acknowledged booking with an open request actionable for request review, progress, or operator reply under the existing ownership and STOP guards. Access to that request grants no additional shipment-write permissions. Close the request when dispatch confirms the change or the desk records that it could not be made.
- **Completion:** ops confirms a change only after authoritative evidence from Dellivery or dispatch. Record the evidence and updated slot. If the request is declined, keep the original slot visible and explain the outcome.
- **Example:** on 23 December at 11:01 pm IST, a request to change 24 December evening to 25 December morning qualifies for standard desk review. Say “24 December evening is still booked. The delivery desk will check whether it can be moved to 25 December morning.” A request from midnight on 24 December takes the same-day path.

**Open decision:** Dellivery ops must approve the midnight cutoff, the same-day response target, and the evidence operators may accept as confirmation. Leave automated amendments gated on a verified amendment contract.

## 5. Implementation order and acceptance

| Priority | Feature slice | Acceptance checks |
| --- | --- | --- |
| P0 | Fixed booking and desk request shown together | Test before midnight, at midnight, and after the booked day. Verify one request under duplicate or concurrent submissions, stale request revisions, and a visible original booking. An acknowledged booking with an open request allows desk progress under ownership and STOP guards. |
| P1 | Clear pending, acknowledged and reconciliation states | Simulate a lost response after commit. One TMS action, no premature receipt, and a timestamped trace visible to ops. During uncertainty, attempted second bookings create no write. |
| P1 | Consistent reason-based menus and confirmations | Verify all NDR reasons in English, Hinglish, Hindi and Tamil. Menu selection uses server-eligible windows and avoids LLM calls. Free text can complete the same path. Correcting a slot invalidates the old button. |
| P1 | STOP, silence and takeover regression | STOP races a queued write and cancels unsent work. Human takeover prevents subsequent automation. One reminder maximum. |
| P2 | Pilot measurement and reporting | Track handoff reason, time to first operator response, accepted recovery actions, matured RTO rate and verified delivery success. Keep sandbox test records out of production outcome metrics. |

Release evidence should include one before/after TMS lookup, one lost-response replay, one change-request timeline, and one multilingual free-text flow. Use synthetic shipments and report TMS acknowledgements separately from delivery outcomes.
