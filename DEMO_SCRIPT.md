# Demo script

## Before recording / before the interview
1. Open the live link (wakes the free host), click **Reset demo data**, confirm.
2. Have the sample list visible on **Process invoice**. Keep one sample PDF on your desktop to show drag-and-drop upload.
3. Speak to an AP manager, not an engineer: money, risk, time.

## 5-minute video (≈ timings)

**0:00–0:40 · Problem and approach**
"AP teams open every invoice, find the PO, check the numbers and decide. The costly mistakes are paying twice, paying for goods that never arrived, and paying into a fraudster's account. I built a process that takes the PDF and returns a decision with its reasons. The key design choice: AI reads the messy document, but plain, auditable rules make the payment decision."

**0:40–1:40 · Happy path: drag `01` in (upload, not the button)**
Narrate the stages as they light up: read the page with the configured vision model → identify the vendor by GSTIN → maths, GST and billed-to-us checks → bank account matches the master → no duplicate → each line matched to PO-4501 and the goods receipt → approved, posted, PO balance updated. Open *Match to PO* and show the line table and the PO-consumed bar.

**1:40–2:10 · Messy input still works: run `03` (scan)**
"This scan has no embedded text. The vision model reads the page image and cites where it found the invoice fields. We can check the cited page, then see the arithmetic and PO checks behind the approval."

**2:10–3:10 · Edge case 1: split PO (`04`)**
"On its own this invoice looks perfect. But Bluestone already billed this PO twice. With those invoices, implementation hours reach 440 against 400 ordered and the PO hits 107.6%. Held, routed to the PO owner, with the exact numbers." Show the cumulative bar.

**3:10–3:50 · Edge case 2: duplicate scan (`05`)**
"This is September's invoice, already paid, re-sent as a scan with the number printed differently. An exact match would miss it and we'd pay twice. Normalised, it's the same invoice: rejected. I skip PO matching on purpose, because it would double-count the PO."

**3:50–4:30 · Edge case 3: bank change (`07`) → review**
"Everything matches, except the bank account isn't the one on file. That's the classic payment-fraud pattern, so it's held and routed to payment security with a call-back instruction." Optionally show `06` instead: no PO number, two candidate POs scored, one-click confirm with a note.

**4:30–5:00 · Dashboard**
Straight-through rate, value approved vs on hold vs prevented, every run clickable to replay. "Next: an email inbox in front of stage 1 and an ERP connector instead of CSVs."

## Live interview run order (rehearse exactly this)
1. Reset → `01` (approved) → run `01` **again** (instantly caught as a duplicate of the run just approved: a nice live moment)
2. `02` (different layout, GST-inclusive → approved with notes)
3. `04` split PO → `05` duplicate scan → `07` bank change
4. `06` no PO → open from **Review queue** → approve with note → **POs & vendors** shows PO-4512 at 100%
5. Dashboard
Rehearse the chosen samples on the deployed URL with the selected vision provider. If the host is unavailable, run the app locally with the same provider credentials and connectivity. Failed extraction can be retried from the run screen.

## Questions to expect, and short answers
- **Why not let the LLM decide?** Payments need to be explainable, repeatable and auditable. The LLM can be wrong confidently; rules can't be wrong silently. AI is used where the mess is: reading.
- **What if extraction is wrong?** Critical fields carry page citations. Arithmetic, GSTIN checksum and independent PO records flag discrepancies. A reviewer can correct fields and rerun the checks.
- **Why hold, not reject, an unknown vendor?** It may be legitimate but not yet onboarded; rejecting would lose a real liability. A blocked vendor is rejected.
- **Why 2% price tolerance but 0% quantity?** Price drift happens (rounding, small surcharges) and is cheap to note. Quantity over-billing means paying for goods you don't have.
- **Two invoices at once?** SQLite serializes the final ledger check and update. Every approval sees the latest recorded PO usage.
- **How does it scale to 500 invoices/month?** The normal path uses one vision request per invoice. Measure provider latency on the deployed app, then add a job queue and workers if needed.
- **What did AI tools do in the build?** Generated test invoices, drafted extraction logic and UI; I designed the process, rules and edge cases, and verified everything with automated tests (decision scenarios and mocked vision payloads).
