# AP Autopilot — invoice PDF → reasoned decision

AI-assisted accounts payable automation 

**Live demo:** https://invoice-automation-4odi.onrender.com/ (first load may take a minute)

A working accounts-payable process. It takes a vendor invoice PDF (text or scanned), reads it, validates it, checks the vendor and bank details, detects duplicates, matches it line by line against the PO and goods receipt (including what was already billed), and produces **Approved / Approved with notes / On hold / Rejected**. Every decision carries a reason, a queue and a next action. The UI shows each stage live, a dashboard covers all runs, and a review queue handles the human-in-the-loop step.

```
Receive → Read & extract → Normalise & identify vendor → Validate → Vendor & bank checks
        → Duplicate check → Match to PO & goods receipt → Decide → Explain & record
```

## Run locally (2 minutes)

Needs Python 3.11+ and a configured vision model provider. Invoice processing supports PDFs of up to 20 pages and 15 MB.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
# open http://localhost:8000
```

Set `OPENAI_API_KEY`, `OPENROUTER_API_KEY` or `ANTHROPIC_API_KEY`, and select the service with `LLM_PROVIDER`. The selected vision model reads every page and receives embedded PDF text as a hint. For pages with little or no embedded text, the app tries local English OCR using Tesseract on PATH. If OCR is unavailable, times out or returns no text, the page image still reaches the model. The app validates the output and runs payment checks locally. A missing provider or failed model response leaves the run available for retry. Reviewers can open model citations, correct values and recheck against the current ledger.

The local Windows launcher defaults to OpenRouter when its key is configured. From the project directory, run `.\runtime\run-local.cmd openai` or `.\runtime\run-local.cmd openrouter` to select a provider explicitly. It reads keys from the environment or the ignored `runtime` directory.

## Deploy 

**Render (free, easiest):** push this folder to a GitHub repo → Render → *New → Blueprint* → pick the repo. `render.yaml` and the `Dockerfile` build the app. Set your selected provider and its API key in Render's environment settings. You get a public `https://ap-autopilot-xxxx.onrender.com` URL.

- Render's free tier sleeps after ~15 min idle. **The first load may take a minute.
- The SQLite file lives on the container disk, so a redeploy starts clean. That's fine for a demo, and the *Reset demo data* button does the same on purpose.

Railway, Fly.io or any Docker host also work: `docker build -t ap-autopilot . && docker run -p 8000:8000 ap-autopilot`.

## Tests

```bash
./run_tests.sh          # decisions and vision request payloads with mocked model responses
./run_tests.sh --ocr    # + OCR stress test: 27 noisy scans, field-level accuracy
python scripts/check_live.py                          # all 9 samples through the REAL model (needs a key)
python scripts/check_live.py gpt-4.1-mini gpt-5.4-mini  # compare models side by side
```

`check_live.py` uses a throwaway database, so demo data is untouched. On a mismatch it prints what the model read and what the checks used.

| Suite | What it proves |
|---|---|
| `test_scenarios.py` | All 9 demo invoices give the expected decision **for the expected reason**; re-submitting an approved invoice is caught as a duplicate; reviewer approval updates PO consumption; non-PDF input is refused |
| `test_robustness.py` | Unseen variants: a vendor in another vendor's layout, a scanned invoice, wrong total, wrong GST type (IGST vs CGST+SGST), price above tolerance, blocked vendor |
| `test_llm_path.py` | All three provider payloads for multipage invoices, model-only fields and retryable failure |
| `test_model_slips.py` | Slips seen with real models: missing row citations (backed by page text instead), wrong GST-inclusive flag (decided by the invoice arithmetic), image-only pages still held |
| `ocr_stress.py` | Standalone local OCR diagnostic on 27 degraded scans. Requires Tesseract and Poppler. |

## Project layout

```
app/
  main.py        HTTP API, live stream (SSE), stats, review endpoint
  pipeline.py    stage orchestration, per-stage timing/records, ledger posting, human review
  extract.py     page rendering, multimodal provider adapters, invoice schema and evidence
  normalise.py   dates, invoice-no./PO normalisation, vendor resolution, tax-inclusive conversion
  rules.py       every business rule + the decision policy (no AI in here)
  gst.py         GSTIN format + checksum
  db.py          SQLite (runs, stages, billed lines, history) + master data loader
static/          single-page UI (process / live run, dashboard, review queue, POs & vendors)
data/            vendor master, POs, PO lines with goods-receipt qty, invoices paid before go-live
samples/         9 demo invoices (3 layouts, 2 scanned) + manifest
scripts/generate_data.py   regenerates data/ and samples/
DESIGN.md        process map, rules, edge cases, assumptions, trade-offs
DEMO_SCRIPT.md   5-minute video script + live-interview run order + likely questions
```

## Configuration (env vars)

| Var | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | enables Claude vision extraction |
| `OPENAI_API_KEY` | - | enables OpenAI vision extraction |
| `OPENROUTER_API_KEY` | - | enables OpenRouter vision extraction |
| `LLM_PROVIDER` | `auto` | `openai`, `openrouter`, or `anthropic`. Auto picks the first configured provider in this order: Claude, OpenAI, OpenRouter |
| `OPENAI_MODEL` | `gpt-5.4-mini` | OpenAI extraction model |
| `OPENROUTER_MODEL` | `google/gemma-4-26b-a4b-it:free` | OpenRouter model ID. Choose a model with image input and JSON output |
| `LLM_MODEL` | `claude-sonnet-5-5` | Claude extraction model |
| `PRICE_TOLERANCE_PCT` | `2` | allowed unit-price increase over PO |
| `PO_VALUE_TOLERANCE_PCT` | `2` | allowed cumulative overrun of PO value |
| `STAGE_DELAY_SECONDS` | `0.5` | pacing so humans can follow the live view (set `0` for raw speed) |
