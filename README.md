# Bedrock Break-Even Sheet

Companion artifact for the FactualMinds blog post **"Bedrock Provisioned Throughput vs On-Demand: Break-Even Math for Production Workloads (2026)"**.

Plug your tokens/month, traffic shape, and model family into the spreadsheet (or the Python CLI) and it tells you whether to buy Provisioned Throughput, stay on-demand, run Batch Inference, or right-size the model first.

## What this is

A small Python script (`bedrock-break-even.py`) and a generated Excel workbook (`bedrock-break-even.xlsx`). Both compute the same five outputs:

- Monthly on-demand cost
- Monthly batch-inference cost
- Monthly provisioned-throughput cost (1-month commit)
- Monthly provisioned-throughput cost (6-month commit)
- Effective Model Unit (MU) utilization

…and reduce them to one of five recommendations: `on_demand`, `provisioned_1mo`, `provisioned_6mo`, `batch_inference`, or `right_size_first`.

The recommendation logic mirrors the optimization order from the blog post — right-size the model first, then trim the prompt, then turn on Prompt Caching, then move async work to Batch, and only then evaluate Provisioned Throughput.

## Why a spreadsheet not a dashboard

This is the working tool, not a polished SaaS. Pricing data lives in code and on the **Pricing constants** sheet — both deliberately auditable in plain text. There is no backend, no telemetry, no live AWS pricing scrape. If AWS publishes a new Sonnet refresh tomorrow, you edit one cell or one constant in the script and re-run. The model behind a recommendation is something you can read in 200 lines of Python, not something you have to trust.

## How to use it

### Option A: spreadsheet

1. Open `bedrock-break-even.xlsx` in Excel, Numbers, or LibreOffice Calc.
2. Edit the **Inputs** sheet:
   - **B2** Model family — dropdown: `haiku`, `nova_micro_lite`, `sonnet`, `opus`, `nova_pro_premier`
   - **B3** Input tokens per month
   - **B4** Output tokens per month
   - **B5** Traffic shape — dropdown: `business_hours_only`, `business_hours_heavy`, `mostly_steady`, `truly_24x7`, `overnight_batch`
   - **B6** Prompt cache hit rate (0..1; e.g. 0.4 means 40% of input tokens hit the cache)
3. Read the **Recommendation** sheet. The four cost cells, the utilization, and the recommendation update live.

The cells you are most likely to want to edit:

- **Inputs!B3 / B4** — your monthly token volume. This is the single biggest lever in the calculation.
- **Inputs!B5** — traffic shape. A 24/7 workload and a business-hours-only workload at the same monthly volume produce different recommendations.
- **Inputs!B6** — prompt cache hit rate. If you have a long static system prompt or RAG context, a cache hit rate of 0.4–0.8 materially shifts the on-demand math.
- **Pricing constants!B4:I8** — per-model rates. Update these whenever AWS refreshes the model.

### Option B: Python CLI

```bash
python bedrock-break-even.py \
  --input-tokens 60_000_000 \
  --output-tokens 20_000_000 \
  --shape mostly_steady \
  --model sonnet \
  --cache-hit-rate 0.4
```

Other flags:

- `--scenarios` — print the five worked scenarios from the blog post as a table
- `--gen-xlsx` — regenerate `bedrock-break-even.xlsx` from current pricing constants
- `--xlsx-path PATH` — write the xlsx somewhere other than the default

### Option C: as a library

```python
from importlib.util import spec_from_file_location, module_from_spec
spec = spec_from_file_location('bbe', 'bedrock-break-even.py')
bbe = module_from_spec(spec); spec.loader.exec_module(bbe)

result = bbe.calculate_break_even(
    input_tokens_per_month=20_000_000,
    output_tokens_per_month=60_000_000,
    traffic_shape='truly_24x7',
    model_family='sonnet',
)
print(result['recommendation'])  # 'provisioned_1mo'
```

## Pricing constants — verify before committing

**The pricing constants in this repo are illustrative, calibrated to make the blog post's five worked scenarios resolve cleanly.** They are not real-time AWS Bedrock rates and they will drift with every model refresh.

Before you use the output of this calculator to size a real Provisioned Throughput commitment:

1. Open the **Pricing constants** sheet (or the `MODEL_FAMILIES` dict in `bedrock-break-even.py`).
2. Cross-check every per-model rate against the current AWS Bedrock pricing page.
3. Update both the script and the spreadsheet with the current numbers.
4. Re-run `make scenarios` and `make test` so the rule-of-thumb floors still produce sensible results for your data.

The structure of the break-even decision (the optimization order, the 60–75% sustained-utilization floor, the model-refresh-cycle hedge that pushes most teams to 1-month commits before 6-month) is more stable than any specific dollar figure in this repo.

## Validation

```bash
make test       # runs the pytest suite — all 5 blog scenarios
make scenarios  # prints the 5 scenarios as a table
make gen-xlsx   # regenerates the spreadsheet from current constants
```

The five scenarios from the FactualMinds blog post are encoded as both `SCENARIOS` in the script and `tests/test_break_even.py`:

| Scenario | Workload | Expected recommendation |
|---|---|---|
| 1 | Internal AI assistant on Haiku, 12M tok/mo, business hours only | `on_demand` |
| 2 | Customer chatbot on Sonnet, 80M tok/mo, 24/7 | `provisioned_1mo` |
| 3 | RAG enterprise search on Sonnet, 350M tok/mo, steady, with caching | `provisioned_6mo` |
| 4 | Overnight document processing on Sonnet, 200M tok/mo | `batch_inference` |
| 5 | Custom fine-tuned Haiku, 30M tok/mo — assess vs RAG | `on_demand` |

`make test` exits non-zero if any of these five scenarios stop matching their expected recommendation — that is the only contract this repo enforces.

## What this does NOT cover

- **Bedrock Agents costs.** Agent-orchestrated invocations consume the underlying model's tokens. If the model is on Provisioned Throughput, the agent draws against the provisioned MU. If you separately budget for "Agent costs" on top of foundation-model costs, you are double-counting — but this calculator does not model the orchestration layer.
- **Knowledge Base baseline OCU costs.** Bedrock Knowledge Base on the OpenSearch Serverless backing store has a 2-OCU minimum at $0.24/OCU-hour — about **$345/month before a single query runs**. This calculator only models inference cost, not retrieval-infrastructure cost. Add Knowledge Base baseline separately.
- **Cross-region inference profiles.** Inference profiles can change effective per-token economics by unlocking capacity that single-region on-demand calls would have throttled. Run the on-demand baseline with profiles enabled before assuming you need Provisioned Throughput for capacity reasons.
- **Fine-tuned-model hosting overhead.** Custom-imported and fine-tuned models on Bedrock are served exclusively via Provisioned Throughput — Scenario 5 reflects the policy decision (do you actually need a fine-tuned model?) rather than a per-token calculation. The calculator returns `on_demand` for that scenario as a "step back, evaluate RAG first" signal, not an instruction.
- **Multi-region active-active provisioned capacity.** Multi-region Provisioned Throughput is purchased per region and adds operational complexity that no spreadsheet can model meaningfully. Treat it the way you would treat multi-region RDS: only when single-region with failover cannot meet your availability or data-residency requirement.
- **Claude Platform on AWS pricing.** Pricing for the new Claude Platform on AWS path was not published as of 2026-05-02. When it lands, this calculator will need a sixth pricing mode.

## Versions tested

- Python 3.10+ (uses `from __future__ import annotations`; tested under 3.13 on macOS)
- openpyxl 3.1+
- pytest 8+
- LibreOffice Calc 25.x — formulas evaluate correctly via `soffice --headless --convert-to xlsx`
- Microsoft Excel — VLOOKUP and nested IF are standard since Excel 2010; no Excel-365-only functions used

## Last updated: 2026-05-02

Verify pricing constants against current AWS Bedrock pricing before relying on this for a commitment.
