# Design notes — PS-1 Invoice processing

## 1. The person behind the workflow
An AP clerk opens each emailed PDF, finds the PO in a spreadsheet, checks the numbers and decides. The expensive mistakes are paying **twice**, paying **for things not received or not ordered**, and paying **into a fraudster's account**. The process is built around preventing those three. Every outcome tells the clerk *why*, *who should act* and *what to do next*.

## 2. Process map

| # | Stage | Input → output | Decision points |
|---|---|---|---|
| 1 | Receive document | upload / email attachment → stored PDF, hash | not a PDF → refused |
| 2 | Read & extract | All PDF pages → structured fields and citations | Send page images and optional embedded text to one configured vision model. Queue provider failures for retry. |
| 3 | Normalise & identify vendor | raw fields → canonical record | vendor by GSTIN (strong) + fuzzy name (second signal); conflict flagged. PO "PO 4503" / "Order Ref: PO-4503" → `PO-4503`; invoice no. `INV/2026/0042` → `INV-2026-42`; GST-inclusive prices → pre-tax. Whether prices include GST is decided by the invoice, not the model's flag: line amounts vs grand total (only when that total is printed on the page), then wording such as "incl. GST", then the model's flag |
| 4 | Validate | record → findings | required fields, line maths, subtotal, subtotal+tax=total, GSTIN checksum, billed-to-us, GST slab, GST type vs place of supply, date sanity, missing page evidence or unreadable fields. A value counts as evidenced if the model cited it or it appears in the page's own text layer / OCR; on image-only pages a citation is required |
| 5 | Vendor & bank | record + vendor master → findings | known? approved/blocked? GSTIN = master? **bank account = master?** |
| 6 | Duplicate check | record + paid history + earlier runs → findings | exact (vendor + normalised number + amount) → reject; same number, different amount → hold; same vendor + amount within 30 days → hold |
| 7 | PO & goods-receipt match | record + PO + GRN + already-billed → findings | PO exists / belongs to vendor / open; infer PO if missing; line-to-line assignment; price variance; **cumulative** qty vs ordered and vs received; **cumulative** PO value. Skipped for confirmed duplicates (would double-count) |
| 8 | Decide | all findings → decision | any reject → Rejected · any hold → On hold · any note → Approved with notes · else Approved |
| 9 | Explain & record | decision → ledger + queue | approved invoices consume PO qty/value so the next invoice is checked against the new balance |

Held invoices go to the review queue. A reviewer can compare citations with the PDF, correct the extraction, confirm an uncited value, choose an inferred PO or resolve an ambiguous PO line, and add a note. Approval rechecks the current rules and posts only when the checks permit it.

## 3. Document extraction and payment controls

- One vision model reads all invoice pages. OpenAI, OpenRouter and Claude share a schema. Embedded text helps the model locate fields, and page citations let AP check the source. The initial request only contains the supplier's document.
- Named rules check document arithmetic, GSTINs, vendor and bank records, duplicates and cumulative quantities against the PO and goods receipt. GSTIN character repairs require a unique checksum-valid candidate.
- Missing or unreadable critical data and unresolved matches go to review. A provider outage leaves the run retryable. Reviews preserve the original extraction and record the corrections and rule results.

## 4. Edge cases (the four headline ones)
1. **Split PO, cumulative overbilling** (`04`). Bluestone bills PO-4472 in milestones. Invoice 3 is fine on its own, but with two earlier paid invoices it reaches 440 of 400 hours and 107.6% of PO value → **hold**, routed to the PO owner. *Reveals: the process has memory, not just per-document checks.*
2. **Duplicate re-sent as a scan in a different number format** (`05`). `INV/2026/0042` vs paid `INV-2026-0042`, read from the scan → **rejected**, PO match skipped. *Reveals: normalisation beats exact matching; duplicates are the costliest AP error.*
3. **No PO reference** (`06`). Kiran has two open POs sharing an item, and the invoice uses abbreviations ("MCB 32A DP"). The process scores both POs on items, prices and open quantity (99% vs 23%), proposes PO-4512 and **holds for one-click confirmation**. *Reveals: inference is allowed, but no paying against an assumed PO without a human.*
4. **Bank details changed** (`07`). Everything else matches perfectly, but the remittance account differs from the master → **hold** and routed to payment security with a call-back instruction. *Reveals: a perfect match is not proof of a legitimate payment (business email compromise).*

Also handled: billed quantity > goods received (`08`), unknown vendor + non-existent PO (`09`), GST-inclusive pricing (`02`), scanned happy path (`03`), wrong total, wrong GST type, price over tolerance, blocked vendor, non-PDF input (see tests).

## 5. Assumptions (stated, so they can be discussed)
- Company: Northwind Retail Pvt Ltd, Delhi (GSTIN 07…). Indian GST: intra-state = CGST+SGST, inter-state = IGST.
- **Tolerances:** unit price may exceed the PO by ≤2% (note, not hold); cumulative PO value may exceed by ≤2%. Quantities have **zero** tolerance; you pay for what was ordered and received. Lower prices are always fine.
- Goods receipt quantity is the "received" quantity on each PO line (3-way match). For services, it is accepted hours/milestones.
- Invoices paid before go-live are seeded as history so duplicate and cumulative checks have context.
- Only approved invoices consume PO balance; held ones count for duplicate detection but not billing until approved.
- Unknown vendor → hold (route to onboarding), not reject: it may be legitimate, it just can't be paid yet. Blocked vendor → reject.
- One invoice is processed at a time (lock) so cumulative checks are never computed on a stale balance.
- A 0.5 s stage delay paces the live view. Extraction latency depends on the configured model and the page count.

## 6. Known limits & what I'd build next
- Email ingestion (IMAP/Gmail watcher) in front of stage 1; the pipeline already takes a file.
- Multi-currency, credit notes, partial-line splits across POs, withholding tax (TDS).
- ERP connectors (Tally/SAP/NetSuite) instead of CSV master data; vendor-master change workflow.
- Learn per-vendor layouts from reviewer corrections; track the auto-approval rate per vendor.
- Role-based approvals and amount-based approval limits.
