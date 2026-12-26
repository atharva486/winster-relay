# Dellivery NDR pilot discovery

Ritu, Head of Last-Mile Operations, owns return costs and the pilot decision. Fatima and the 40-person Gurugram desk own customer follow-up. Karan owns the transport management system (TMS). The customer decides what happens to the parcel. The courier needs one accurate instruction on the next run. Brands bear ₹150–200 in two-way freight per return.

Today a courier records a non-delivery report (NDR), the desk works a spreadsheet and calls customers, reaches about 35%, and often reaches them after the return has begun. About 18% of COD shipments fail their first attempt. First-attempt failure and final return measure different stages.

## Pilot boundary

Contact each eligible NDR customer in their preferred language within 30 minutes. Handle scheduling, address and landmark correction, prepaid requests, and confirmed returns. Provide a live desk queue, single-owner takeover, and one reminder before handoff. Production WhatsApp onboarding, collecting payments, refunds, discounts, free-delivery offers and voice outreach are outside the five-day pilot. TMS issues payment links.

The supplied 2,000 COD events cover ten brands and include 1,015 second attempts. An AWB identifies a shipment, while an NDR identifies an incident. Use both. The 300 labeled conversations span four language styles and five brands. They measure handling quality. They cannot establish delivery uplift.

## Decision after four weeks

Client targets are pilot-brand RTO below 24% from 31%, successful re-attempts above 70%, and median resolution under two hours. Confirm the historical RTO denominator with Ritu before comparison. Agree a comparable manual cohort by brand, NDR reason and attempt number. Report immature cohorts separately. Finance wants an explanation above ₹10 per rescue.

Week one measures outreach latency and coverage, replies versus the 35% phone baseline, confirmed actions, matured delivery outcomes, duplicate or wrong instructions, opt-out breaches, desk backlog and cost. Review erroneous decisions with Fatima daily. Verify courier-app visibility with Karan on a test shipment. Sandbox acceptance alone cannot establish that visibility.

## Risks and open evidence

A lost response can hide an accepted write. A late confirmation can apply to an obsolete slot. The poller can miss events across shifting pages. Free-text addresses can leak through prompts or tracing. Human takeover can race an in-flight action. Controls and failure tests are in the software specification. Confirm TMS retention of idempotency keys, lifecycle fields, pagination ordering, and the desk’s reminder timing before live rollout.

Source — [pilot brief, kickoff and datasets](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797841775583-dellivery_pack_v1.1.zip).
