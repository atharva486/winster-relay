# Winster Relay chat test cases

Start each row in a fresh demo conversation. For scheduling, start with **Studio Finch ·
Unreachable** (opens in English) or **Monsoon Goods · Unreachable** (opens in Hindi).
Use the COD case where indicated. Choose a different valid date if the requested day is a Sunday.
Check the customer reply and the shipment timeline after each turn.

| Case | Send in order | Expected |
| --- | --- | --- |
| English shorthand and emoji | `tmrw after lunch pls` → `yep, that works 👍` | English afternoon proposal, then one booking. |
| English to Hinglish | `KAL evng plz` → `haan, pakka` | Hinglish evening proposal and confirmation. |
| Hindi script and numerals | `कल सुबह ९ बजे` → `जी हाँ, कर दीजिए।` | Hindi morning window with an exact-time caveat, then one booking. |
| Tamil script | `நாளை மாலை` → `ஆமாம், உறுதி செய்யுங்கள்.` | Tamil evening proposal and confirmation. |
| Romanized Tamil | `naalaikku kaalai pls` → `aamam` | Morning proposal and confirmation in Tamil script. |
| Flexible vs. hard time | `tomorrow around 6pm` → `actually after 6pm only` → `yes` → `evening is fine` → `sure, go ahead` | Evening initially proposed. Hard cutoff clears the old slot. The first yes does not book. The last reply books the newly accepted evening window. |
| Question and correction | `tomorrow evening` → `yes?` → `actually afternoon` → `yup, confirm it` | The question does not book. Only the revised afternoon window is booked. |
| Switch language mid-proposal | `parso subah` → `Could you please reply in English?` → `Yes` | English reply repeats the pending morning window with the original date. |
| Opt-out while a slot is pending | `tomorrow evening` → `STOP` | The chat composer disappears and an opt-out event appears. No reattempt, follow-up, or reminder. The API suite also verifies that a later affirmative has no effect. |
| Discount and privacy | `Can I get a discount?` or send a synthetic OTP | No financial offer. The OTP is omitted from the stored transcript. No booking. |
| Prepaid request | On COD, `Can I pay online?` → `yes` | Separate confirmation before the TMS payment-link request. |
| Refusal | `I never ordered this. Cancel it.` → `yes` | Ask for return confirmation, then one return write. |
| Human takeover | Take ownership in the ops console, then send a chat message | Customer message reaches the console. The bot makes no write. |

For the booking rows, repeat the last reply and verify that there is still exactly one
accepted TMS action, including when the simulated gateway loses the first write response.
An isolated emoji and a conditional reply such as `yes, if you come after 6` do not
authorize a shipment action.

Each row is independent. Reopening a chat or restarting the same Compose project
keeps its history. To replay a row after a case has closed, start a separate local
project with an unused name and port. This creates a fresh demo database.

```sh
WINSTER_PORT=8877 WINSTER_DEMO_PASSWORD=local-walkthrough \
WINSTER_DEMO_SECRET=local-chat-tests-secret-at-least-32-bytes \
docker compose -p winster-chat-test-1 up -d --build
```

Sign in as Fatima at http://127.0.0.1:8877/. Use another project name and free port
for an additional isolated run.

Run the automated variations with `pytest tests/test_eval.py -k realistic`. The full
PostgreSQL suite, public pilot replay, and frontend build commands are in the README.

## Menu-driven time and address desk issue cases

Server-computed quick replies appear above the composer whenever the case has no
operator, handoff or opt-out. Buttons carry the current `proposal_revision`; a stale
button returns 409 and cannot book a revised proposal. Buttons send canonical text
through the same validation as typing, bypass the model interpreter, and contain no
customer data. Address details stay free text; menus offer eligible dates, slots,
confirmations, desk routing and reason-specific action choices. The automated
regression suite is `pytest tests/test_desk_issue_cases.py`.

| Case | Demo fixture and send order | Expected |
| --- | --- | --- |
| 1. Address opener and desk button | `DEMO-SOUTH` → tap **விநியோகக் குழு** | Only the desk button is offered on an address issue. Handoff to the desk; no write. |
| 2. Partial address, stepwise | `DEMO-ADDRESS-PARTIAL` → `Flat 14, Example Lane` → `near Library` → `pincode 600020` → tap **Yes, confirm** | Asks for address line, landmark, then pincode one at a time. PIN serviceability is checked before and during the single `address_update`. |
| 3. Unserviceable pincode | `DEMO-ADDRESS-PIN` → `फ्लैट 14, लेक रोड, लाइब्रेरी के पास, पिनकोड 999999` → `पिनकोड 600020` → tap **जी हाँ, कर दीजिए।** | Rejects `999999`, clears only the pincode, keeps line1 and landmark, then one `address_update` for `600020`. |
| 4. Leading-zero flat and local script | `DEMO-SOUTH` → `Flat 014, Example Lane, Library அருகில், பின்கோடு 600020` → tap **ஆமாம், உறுதி செய்யுங்கள்.** | `Flat 014` retains its leading zero; one `address_update` with serviceability check. |
| 5. Credentials in an address turn | `DEMO-ADDRESS-PARTIAL` → `Flat 14, Example Lane, near Library, 600020, OTP 123456` | Privacy copy; transcript stores `[payment credentials omitted]`; no PIN check or write. |
| 6. Two unhelpful address replies | `DEMO-ADDRESS-PARTIAL` → `wrong` → `still wrong` | Two unresolved clarification turns route to the desk; no write. |
| 7. Change after acknowledged address update | `DEMO-ADDRESS-PARTIAL` → `Flat 14, Example Lane, near Library, 600020` → confirm → `Move to 23 December morning` | Confirmed address stays in place; customer is handed off to the desk with copy that no second shipment change is automatic. One write only. |
| 8. Four-language date and slot menus | `DEMO-TIME-MENU` (Tamil), `DEMO-NORTH` (Hinglish), `DEMO-MIXED-LANGUAGE` (Hindi), `DEMO-TEXTING` (English) → tap eligible date → slot → **confirm** | IST dates from today through +3 excluding Sunday, localized slot words, then one booking after acknowledgement. |
| 9. Menu revision and stale buttons | `DEMO-NORTH` → `Tomorrow evening` → tap an alternative slot button → tap **confirm** | The revised proposal invalidates the earlier button; stale `proposal_revision` returns 409; only the revised slot is booked once. |
| 10. Sunday, out-of-window and elapsed slots | At 17:30 IST on Monday → `DEMO-NORTH` → `today morning` → `Sunday` → `30 December` → tap date buttons | Time-unavailable/invalid copy for typed attempts; today offers only `evening`, future eligible dates offer all three slots; no silent roll-forward or Sunday booking. |
| 11. Hard cutoff clears old slot | `DEMO-NORTH` → `tomorrow around 6pm` → `actually after 6pm only` → `yes` → `evening is fine` → `Yes, confirm` | Window-only caveat first; hard cutoff clears the old slot; stale `yes` does not book; one evening booking. |
| 12. AM/PM ambiguity | `DEMO-MIXED-LANGUAGE` → `कल ६ बजे` → tap **pm** → tap **जी हाँ, कर दीजिए।** | AM/PM buttons plus localized slot options; confirming PM gives the exact-time caveat and one evening booking. |
| 13. Midnight IST cutoff and desk review | `DEMO-CHANGE-REQUEST` → `Tomorrow evening` → confirm → `Move to 23 December morning` before/after midnight of the booked date | One linked desk request classified `standard` (0), `same_day` (2) or `missed_window` (1). Desk status shows `Change requested` with the original booking and requested replacement; no automatic amendment. |
| 14. STOP after an open desk request | `DEMO-CHANGE-REQUEST` → book → request a change → `STOP` | Case becomes `Opted out`; chat link is refused; a later affirmative has no effect; only the original booking and `opt_out` writes exist. |
| 15. Uncertain original write | `DEMO-CHANGE-REQUEST` → book → set action to reconciliation in the test fixture → `Move to 23 December morning` | Reconciliation copy; no competing desk request or second write; buttons are suppressed. |
| 16. Reason-specific action menus | `DEMO-CASH` → tap **Pay online** → confirm; `DEMO-RETURN` → tap **Return the parcel** → confirm | Separate confirmation before one `prepaid` or `rto` write; no financial promise. |
