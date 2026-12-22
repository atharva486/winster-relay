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
