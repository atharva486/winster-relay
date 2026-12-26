# Winster Relay walkthrough

## Three-minute submission video

| Time | Show | Say |
| --- | --- | --- |
| 0:00–0:25 | Recovery desk with an open address issue | “When a cash-on-delivery attempt fails, Dellivery ops calls the customer to work out what happened. If the parcel gets returned, the brand pays ₹150–₹200. Winster Relay helps the customer resolve the issue and gives ops a record of what happened.” |
| 0:25–1:25 | Open the case’s **Chat link** and act as the customer | “The courier couldn’t find this address. I’ll give the flat and street, then type ‘um its near Library’ like a customer would.” Enter a serviceable pincode, show the address summary, then confirm. Use a fresh test shipment and a synthetic address. |
| 1:25–2:05 | Return to the desk and open the shipment timeline | “Here’s the customer’s confirmation and the TMS acknowledgement. We can see what was sent and whether it succeeded.” If the case is connected to the live sandbox, show the shipment response before and after using the same tenant and AWB. Hide the authorization tab and key. |
| 2:05–2:35 | Show a fresh unreachable case and its date and slot menu. Point to **Take over** on the desk | “Customers can use the menu for a quick rebooking. They can also type a reply or ask for the delivery desk. Ops can take over the conversation with the context already in front of them.” |
| 2:35–3:00 | Show the ops metrics | “For week one I’d track accepted recovery actions, median time to resolve, and actual re-attempt success and returns once the outcomes mature. I’d compare those with similar cases worked manually.” |

Rehearse with fresh cases before recording. If a TMS write is pending, use the timeline to explain that the app waits for acknowledgement. Label simulated TMS footage and keep customer identifiers and credentials off screen.

## Five-minute browser demo

1. Sign in to the local Recovery desk as Fatima. Open **Unreachable**, choose **Chat link**, and open the private customer chat.
2. Send `Kal subah bhej do`. After the morning summary, send `Haan, par dopahar`. Confirm the afternoon proposal with `Haan sahi hai`.
3. Return to the desk. The simulator accepts the booking and drops the first response. The timeline should show two send authorizations and one acknowledgement. The customer sees the confirmed afternoon slot.
4. Open **Address issue** in a second chat. Send `முகவரி தவறு. Flat 14, Example Lane, Library அருகில், பின்கோடு 999999`. The simulator rejects that pincode. Correct it to `600020`, or take over as Fatima and send an operator message from the desk.
5. Run the [pilot evaluation](../README.md#checkpoint-8--pilot-evaluation). The public cases exercise all four supported language styles. The scorer checks the simulated remote ledger and flags an extra booking even if it has a different idempotency key.

The demo sends no external invitations. A ready chat does not count as real customer contact. An accepted recovery action does not establish final delivery.

## Wrong-reschedule role-play

“The customer confirmed afternoon and our service submitted morning. I’ve paused competing changes to this shipment. Fatima is coordinating the correction with dispatch. I’ll verify the courier instruction before we update the customer.”

Compare the customer’s confirmation, exact submitted payload, TMS acknowledgement and courier state. Keep any ambiguous write in reconciliation under its original idempotency key. Identify other affected shipments, notify the ops owner, and add the scenario to regression tests. Confirm the correction with dispatch before claiming it reached the courier.

## Week one

Track the 30-minute invitation SLA when a real outbound channel is connected. Measure replies, correct accepted actions, queue age, handoffs, opt-outs, duplicate instructions and median time to resolution. Compare matured RTO and re-attempt outcomes with a manual cohort matched by brand, incident reason and attempt number. Separate confirmed TMS actions from eventual deliveries. Use the agreed cohort to evaluate the client targets of under 24% RTO, over 70% re-attempt success and median resolution under two hours.

## Live acceptance

The browser walkthrough uses a synthetic TMS. The replacement sandbox was verified through both evaluator routes, including a reattempt whose first successful write response was deliberately dropped and safely replayed. Public HTTPS hosting and provider-backed outbound invitations remain separate rollout steps. Keep evaluator credentials separate from operational tenants.
