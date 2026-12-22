# Winster Relay walkthrough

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
