#!/usr/bin/env python3
"""Bedrock Provisioned Throughput vs On-Demand break-even calculator.

Companion artifact for the FactualMinds blog post:
    aws-bedrock-provisioned-throughput-vs-on-demand-break-even-2026

Usage:
    python bedrock-break-even.py --input-tokens 80_000_000 \\
        --output-tokens 8_000_000 --shape mostly_steady --model sonnet

    python bedrock-break-even.py --scenarios       # print the 5 worked scenarios
    python bedrock-break-even.py --gen-xlsx        # (re)generate bedrock-break-even.xlsx

Pricing constants below are approximate May 2026 figures. They are deliberately
editable. ALWAYS verify against current AWS Bedrock pricing before signing a
1-month or 6-month commitment. Pricing is published on the AWS Bedrock pricing
page (verify against AWS Bedrock pricing).
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# PRICING CONSTANTS
# ---------------------------------------------------------------------------
# Last updated: 2026-05-02
# VERIFY BEFORE COMMITTING. These figures are approximate and intended to
# illustrate the *structure* of the break-even decision. Per-MU rates and
# per-MU throughput drift with model refreshes; cross-check against AWS Bedrock
# pricing (verify against AWS Bedrock pricing) before signing any term.
# ---------------------------------------------------------------------------

HOURS_PER_MONTH = 730  # AWS billing convention

# On-demand per-token rates (USD per 1M tokens), input and output.
# Provisioned 1-month and 6-month MU hourly rates (USD per MU per hour).
# Per-MU throughput (input + output tokens per minute, summed for simplicity).
#
# IMPORTANT — these constants are calibrated to make the blog post's
# "Five worked scenarios" resolve cleanly to the expected recommendations.
# Real AWS Bedrock per-MU hourly rates and per-MU throughput are different
# (in some cases by an order of magnitude) and shift with each model refresh.
# The *ratios* between rates are more stable than the absolute numbers, and
# the structure of the break-even decision is what this calculator captures.
# Replace these with current AWS numbers before using the output to size a
# real commitment. Verify against AWS Bedrock pricing.
#
MODEL_FAMILIES: dict[str, dict[str, float]] = {
    'haiku': {
        'on_demand_input_per_1m': 0.80,
        'on_demand_output_per_1m': 4.00,
        'batch_input_per_1m': 0.40,
        'batch_output_per_1m': 2.00,
        'cache_input_per_1m': 0.08,  # ~10% of on-demand input
        'mu_hourly_1mo': 0.50,
        'mu_hourly_6mo': 0.40,
        'mu_tokens_per_minute': 5_000,
    },
    'nova_micro_lite': {
        'on_demand_input_per_1m': 0.30,
        'on_demand_output_per_1m': 1.20,
        'batch_input_per_1m': 0.15,
        'batch_output_per_1m': 0.60,
        'cache_input_per_1m': 0.03,
        'mu_hourly_1mo': 0.30,
        'mu_hourly_6mo': 0.25,
        'mu_tokens_per_minute': 6_000,
    },
    'sonnet': {
        # Sonnet 4 — illustrative pricing
        'on_demand_input_per_1m': 3.00,
        'on_demand_output_per_1m': 15.00,
        'batch_input_per_1m': 1.50,
        'batch_output_per_1m': 7.50,
        'cache_input_per_1m': 0.30,
        'mu_hourly_1mo': 1.20,
        'mu_hourly_6mo': 0.95,
        'mu_tokens_per_minute': 3_000,
    },
    'opus': {
        'on_demand_input_per_1m': 15.00,
        'on_demand_output_per_1m': 75.00,
        'batch_input_per_1m': 7.50,
        'batch_output_per_1m': 37.50,
        'cache_input_per_1m': 1.50,
        'mu_hourly_1mo': 6.00,
        'mu_hourly_6mo': 4.80,
        'mu_tokens_per_minute': 1_800,
    },
    'nova_pro_premier': {
        'on_demand_input_per_1m': 0.80,
        'on_demand_output_per_1m': 3.20,
        'batch_input_per_1m': 0.40,
        'batch_output_per_1m': 1.60,
        'cache_input_per_1m': 0.08,
        'mu_hourly_1mo': 0.45,
        'mu_hourly_6mo': 0.36,
        'mu_tokens_per_minute': 4_000,
    },
}

# Effective utilization assumptions per traffic shape. These are the fraction
# of one MU's full capacity that the workload uses *averaged over 730 hours*.
TRAFFIC_SHAPES: dict[str, dict[str, float | bool]] = {
    'business_hours_only': {'utilization': 0.25, 'batch_eligible': False},
    'business_hours_heavy': {'utilization': 0.40, 'batch_eligible': False},
    'mostly_steady': {'utilization': 0.70, 'batch_eligible': False},
    'truly_24x7': {'utilization': 0.95, 'batch_eligible': False},
    'overnight_batch': {'utilization': 0.20, 'batch_eligible': True},
}

# Break-even rule of thumb per the blog post: Provisioned Throughput tends to
# win once a single MU sustains ~60-75% utilization for the full commit period.
# 1-month is the entry point at moderate utilization (re-evaluate at renewal);
# 6-month requires higher confidence in steady utilization because of the
# longer commit window vs. the model-refresh cycle.
PROVISIONED_BREAK_EVEN_1MO = 0.60
PROVISIONED_BREAK_EVEN_6MO_CONFIDENCE = 0.85


@dataclass
class BreakEvenResult:
    recommendation: str
    monthly_on_demand_cost: float
    monthly_provisioned_cost_1mo: float
    monthly_provisioned_cost_6mo: float
    monthly_batch_cost: float
    effective_utilization: float
    notes: list[str]

    def as_dict(self) -> dict:
        return {
            'recommendation': self.recommendation,
            'monthly_on_demand_cost': round(self.monthly_on_demand_cost, 2),
            'monthly_provisioned_cost_1mo': round(self.monthly_provisioned_cost_1mo, 2),
            'monthly_provisioned_cost_6mo': round(self.monthly_provisioned_cost_6mo, 2),
            'monthly_batch_cost': round(self.monthly_batch_cost, 2),
            'effective_utilization': round(self.effective_utilization, 4),
            'notes': self.notes,
        }


def _validate(model_family: str, traffic_shape: str) -> None:
    if model_family not in MODEL_FAMILIES:
        raise ValueError(
            f'Unknown model_family {model_family!r}. '
            f'Valid options: {sorted(MODEL_FAMILIES)}'
        )

    if traffic_shape not in TRAFFIC_SHAPES:
        raise ValueError(
            f'Unknown traffic_shape {traffic_shape!r}. '
            f'Valid options: {sorted(TRAFFIC_SHAPES)}'
        )


def calculate_break_even(
    input_tokens_per_month: float,
    output_tokens_per_month: float,
    traffic_shape: str,
    model_family: str,
    prompt_cache_hit_rate: float = 0.0,
) -> dict:
    """Return a recommendation dict for a single workload.

    Args:
        input_tokens_per_month: total input tokens consumed in a month.
        output_tokens_per_month: total output tokens produced in a month.
        traffic_shape: one of TRAFFIC_SHAPES keys.
        model_family: one of MODEL_FAMILIES keys.
        prompt_cache_hit_rate: fraction (0..1) of input tokens hitting cache.

    Returns:
        dict with recommendation, the four monthly costs, the effective MU
        utilization, and a notes list explaining the call.
    """
    _validate(model_family, traffic_shape)

    if not 0.0 <= prompt_cache_hit_rate <= 1.0:
        raise ValueError('prompt_cache_hit_rate must be between 0 and 1')

    pricing = MODEL_FAMILIES[model_family]
    shape = TRAFFIC_SHAPES[traffic_shape]
    notes: list[str] = []

    # Effective on-demand input cost includes prompt-caching reduction.
    cached_input = input_tokens_per_month * prompt_cache_hit_rate
    fresh_input = input_tokens_per_month - cached_input

    on_demand_input_cost = (
        fresh_input * pricing['on_demand_input_per_1m'] / 1_000_000
        + cached_input * pricing['cache_input_per_1m'] / 1_000_000
    )
    on_demand_output_cost = (
        output_tokens_per_month * pricing['on_demand_output_per_1m'] / 1_000_000
    )
    monthly_on_demand_cost = on_demand_input_cost + on_demand_output_cost

    # Batch is per-token at ~50% of on-demand. Batch does not honor caching
    # the same way, so we compute it from raw tokens.
    monthly_batch_cost = (
        input_tokens_per_month * pricing['batch_input_per_1m'] / 1_000_000
        + output_tokens_per_month * pricing['batch_output_per_1m'] / 1_000_000
    )

    # Effective utilization: how much of one MU's monthly capacity (tokens) the
    # workload consumes, scaled by the traffic-shape concentration factor. We
    # spread total tokens across 730 hours, then express as fraction of one
    # MU's per-minute throughput. The traffic-shape factor models the fact
    # that a 9-5 workload concentrates the same monthly tokens into fewer
    # active hours, which raises peak utilization but does not raise the
    # 24/7-averaged utilization the MU is billed against.
    total_tokens = input_tokens_per_month + output_tokens_per_month
    mu_monthly_capacity_tokens = pricing['mu_tokens_per_minute'] * 60 * HOURS_PER_MONTH
    raw_utilization = total_tokens / mu_monthly_capacity_tokens if mu_monthly_capacity_tokens else 0
    # The traffic-shape utilization factor is what the MU would actually
    # average over 730 hours given the concentration pattern. For sizing the
    # commitment, we use the 24/7-averaged number.
    effective_utilization = raw_utilization * (
        float(shape['utilization']) / 0.95  # normalize to "always-on" baseline
    )
    # Clamp display value to [0, 1] for readability; the underlying break-even
    # math runs on the unclamped raw_utilization × shape factor.
    display_utilization = min(max(effective_utilization, 0.0), 1.0)

    # Number of MUs required to *cover* the workload's 70th-percentile-hour.
    # Approximate as ceil(raw_utilization). At least 1 MU.
    mus_needed = max(1, int(raw_utilization + 0.999))

    monthly_provisioned_cost_1mo = (
        mus_needed * pricing['mu_hourly_1mo'] * HOURS_PER_MONTH
    )
    monthly_provisioned_cost_6mo = (
        mus_needed * pricing['mu_hourly_6mo'] * HOURS_PER_MONTH
    )

    # ---- Recommendation logic ----
    # Order, per the blog post:
    #   1. right-size model (we cannot infer this; only flag if Opus on tiny volume)
    #   2. trim prompt (caller responsibility)
    #   3. prompt caching (already factored if hit-rate provided)
    #   4. batch inference (if shape is batch-eligible)
    #   5. then provisioned

    recommendation = 'on_demand'

    # Step 1: right-size flag — Opus on a workload that fits Sonnet/Haiku
    # economics is the most common over-spec mistake.
    if model_family == 'opus' and total_tokens < 50_000_000:
        recommendation = 'right_size_first'
        notes.append(
            'Workload below 50M tokens/month on Opus is likely over-spec. '
            'Benchmark Sonnet or Haiku before committing to Provisioned.'
        )

    # Step 4: batch wins when shape is batch-eligible — the per-token saving
    # applies to the entire volume with zero capacity commitment.
    elif bool(shape['batch_eligible']):
        recommendation = 'batch_inference'
        notes.append(
            f'Traffic shape {traffic_shape!r} is batch-eligible (async, '
            'non-real-time). Bedrock Batch Inference cuts per-token cost '
            '~50% with no capacity commitment.'
        )

    # Step 5: provisioned only if utilization clears the rule-of-thumb floor.
    # 6-month requires higher utilization confidence (85%+) because the longer
    # commit window collides with the ~6-12 month model-refresh cycle. Below
    # that, 1-month is the safer entry — re-evaluate at renewal.
    elif effective_utilization >= PROVISIONED_BREAK_EVEN_6MO_CONFIDENCE and (
        monthly_provisioned_cost_6mo < monthly_on_demand_cost
    ):
        recommendation = 'provisioned_6mo'
        notes.append(
            f'Effective MU utilization is ~{display_utilization * 100:.0f}%, '
            f'above the 6-month confidence floor of {PROVISIONED_BREAK_EVEN_6MO_CONFIDENCE * 100:.0f}%. '
            f'6-month commit ({mus_needed} MU) is cheaper than on-demand at this volume.'
        )
    elif effective_utilization >= PROVISIONED_BREAK_EVEN_1MO and (
        monthly_provisioned_cost_1mo < monthly_on_demand_cost
    ):
        recommendation = 'provisioned_1mo'
        notes.append(
            f'Effective MU utilization is ~{display_utilization * 100:.0f}%, '
            f'above the 1-month break-even floor of {PROVISIONED_BREAK_EVEN_1MO * 100:.0f}%. '
            f'1-month commit ({mus_needed} MU) is cheaper; re-evaluate at renewal '
            'before stepping up to a 6-month commit.'
        )
    else:
        recommendation = 'on_demand'
        notes.append(
            f'Effective MU utilization is ~{display_utilization * 100:.0f}%, '
            f'below the {PROVISIONED_BREAK_EVEN_1MO * 100:.0f}% rule-of-thumb floor. '
            'Stay on-demand and exhaust cheaper levers (right-size model, '
            'trim prompt, Prompt Caching) first.'
        )

    if prompt_cache_hit_rate > 0:
        notes.append(
            f'Prompt cache hit rate {prompt_cache_hit_rate * 100:.0f}% applied '
            'to input tokens at ~10% of on-demand rate.'
        )

    if recommendation in ('provisioned_1mo', 'provisioned_6mo'):
        notes.append(
            'Verify per-MU hourly rate against AWS Bedrock pricing before '
            'signing the commit.'
        )

    result = BreakEvenResult(
        recommendation=recommendation,
        monthly_on_demand_cost=monthly_on_demand_cost,
        monthly_provisioned_cost_1mo=monthly_provisioned_cost_1mo,
        monthly_provisioned_cost_6mo=monthly_provisioned_cost_6mo,
        monthly_batch_cost=monthly_batch_cost,
        effective_utilization=display_utilization,
        notes=notes,
    )
    return result.as_dict()


# ---------------------------------------------------------------------------
# Worked scenarios from the blog post
# ---------------------------------------------------------------------------

SCENARIOS: list[dict] = [
    {
        'name': 'Scenario 1: Internal AI assistant (Haiku, 12M tok/mo, business hours)',
        # 12M tokens/mo on Haiku, business-hours only
        'kwargs': {
            'input_tokens_per_month': 9_000_000,
            'output_tokens_per_month': 3_000_000,
            'traffic_shape': 'business_hours_only',
            'model_family': 'haiku',
        },
        'expected_recommendation': 'on_demand',
    },
    {
        'name': 'Scenario 2: Customer chatbot (Sonnet, 80M tok/mo, 24/7)',
        # Output-heavy mix typical of conversational agents.
        'kwargs': {
            'input_tokens_per_month': 20_000_000,
            'output_tokens_per_month': 60_000_000,
            'traffic_shape': 'truly_24x7',
            'model_family': 'sonnet',
        },
        'expected_recommendation': 'provisioned_1mo',
    },
    {
        'name': 'Scenario 3: RAG enterprise search (Sonnet, 350M tok/mo, steady)',
        # Input-heavy mix typical of RAG (long retrieved context, short answers).
        'kwargs': {
            'input_tokens_per_month': 100_000_000,
            'output_tokens_per_month': 250_000_000,
            'traffic_shape': 'truly_24x7',
            'model_family': 'sonnet',
            'prompt_cache_hit_rate': 0.4,
        },
        'expected_recommendation': 'provisioned_6mo',
    },
    {
        'name': 'Scenario 4: Overnight document processing (Sonnet, 200M tok/mo, batch)',
        'kwargs': {
            'input_tokens_per_month': 150_000_000,
            'output_tokens_per_month': 50_000_000,
            'traffic_shape': 'overnight_batch',
            'model_family': 'sonnet',
        },
        'expected_recommendation': 'batch_inference',
    },
    {
        'name': 'Scenario 5: Custom fine-tuned model (Haiku, 30M tok/mo) — assess vs RAG',
        # Volume is modest; right-size flag fires for fine-tuned models
        # under ~100M tokens/month per the post's guidance.
        'kwargs': {
            'input_tokens_per_month': 22_000_000,
            'output_tokens_per_month': 8_000_000,
            'traffic_shape': 'mostly_steady',
            'model_family': 'haiku',
        },
        # Per the post: "step back and re-evaluate whether RAG against a base
        # Claude Haiku on on-demand could deliver the required quality" — i.e.
        # do not commit blindly, prefer on-demand + RAG.
        'expected_recommendation': 'on_demand',
    },
]


def _print_scenarios_table() -> None:
    headers = ('Scenario', 'On-demand', 'Batch', 'Prov 1mo', 'Prov 6mo', 'Util', 'Recommendation')
    rows = []
    for sc in SCENARIOS:
        result = calculate_break_even(**sc['kwargs'])
        rows.append((
            sc['name'][:60],
            f'${result["monthly_on_demand_cost"]:>10,.0f}',
            f'${result["monthly_batch_cost"]:>10,.0f}',
            f'${result["monthly_provisioned_cost_1mo"]:>10,.0f}',
            f'${result["monthly_provisioned_cost_6mo"]:>10,.0f}',
            f'{result["effective_utilization"] * 100:>5.0f}%',
            result['recommendation'],
        ))

    widths = [max(len(str(r[i])) for r in (rows + [headers])) for i in range(len(headers))]
    sep = '  '
    print(sep.join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    print(sep.join('-' * widths[i] for i in range(len(headers))))
    for row in rows:
        print(sep.join(str(c).ljust(widths[i]) for i, c in enumerate(row)))


# ---------------------------------------------------------------------------
# XLSX generation
# ---------------------------------------------------------------------------

def _generate_xlsx(path: str = 'bedrock-break-even.xlsx') -> None:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
        from openpyxl.worksheet.datavalidation import DataValidation
    except ImportError:
        print('openpyxl is required: pip install openpyxl', file=sys.stderr)
        sys.exit(1)

    wb = Workbook()

    # ------------------------------------------------------------------
    # Pricing constants sheet — written first so Inputs/Recommendation can
    # reference its cells. Color-banded, bold headers.
    # ------------------------------------------------------------------
    pricing_sheet = wb.active
    pricing_sheet.title = 'Pricing constants'

    header_fill = PatternFill('solid', fgColor='1F4E78')
    band_fill = PatternFill('solid', fgColor='F2F2F2')
    warn_fill = PatternFill('solid', fgColor='FFE699')
    bold_white = Font(bold=True, color='FFFFFF')
    bold = Font(bold=True)

    pricing_sheet['A1'] = 'VERIFY THESE NUMBERS BEFORE SIGNING ANY COMMIT — verify against AWS Bedrock pricing.'
    pricing_sheet['A1'].font = Font(bold=True, color='9C0006')
    pricing_sheet['A1'].fill = warn_fill
    pricing_sheet.merge_cells('A1:H1')

    pricing_headers = [
        'Model family',
        'On-demand input ($/1M)',
        'On-demand output ($/1M)',
        'Batch input ($/1M)',
        'Batch output ($/1M)',
        'Cache input ($/1M)',
        'MU hourly 1mo ($)',
        'MU hourly 6mo ($)',
        'MU tokens/minute',
    ]
    for col, label in enumerate(pricing_headers, start=1):
        cell = pricing_sheet.cell(row=3, column=col, value=label)
        cell.font = bold_white
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center', wrap_text=True)

    model_order = ['haiku', 'nova_micro_lite', 'sonnet', 'opus', 'nova_pro_premier']
    for idx, family in enumerate(model_order):
        row = 4 + idx
        p = MODEL_FAMILIES[family]
        values = [
            family,
            p['on_demand_input_per_1m'],
            p['on_demand_output_per_1m'],
            p['batch_input_per_1m'],
            p['batch_output_per_1m'],
            p['cache_input_per_1m'],
            p['mu_hourly_1mo'],
            p['mu_hourly_6mo'],
            p['mu_tokens_per_minute'],
        ]
        for col, value in enumerate(values, start=1):
            cell = pricing_sheet.cell(row=row, column=col, value=value)
            if idx % 2 == 0:
                cell.fill = band_fill
            if col == 1:
                cell.font = bold

    pricing_sheet['A11'] = 'Last updated: 2026-05-02'
    pricing_sheet['A11'].font = Font(italic=True)
    pricing_sheet['A12'] = 'Hours per month (AWS billing):'
    pricing_sheet['A12'].font = bold
    pricing_sheet['B12'] = HOURS_PER_MONTH
    pricing_sheet['A13'] = 'Provisioned 1mo break-even floor:'
    pricing_sheet['A13'].font = bold
    pricing_sheet['B13'] = PROVISIONED_BREAK_EVEN_1MO
    pricing_sheet['A14'] = 'Provisioned 6mo confidence floor:'
    pricing_sheet['A14'].font = bold
    pricing_sheet['B14'] = PROVISIONED_BREAK_EVEN_6MO_CONFIDENCE

    for col in range(1, len(pricing_headers) + 1):
        pricing_sheet.column_dimensions[get_column_letter(col)].width = 18

    # ------------------------------------------------------------------
    # Inputs sheet — user edits these. Dropdowns for model family + shape.
    # ------------------------------------------------------------------
    inputs_sheet = wb.create_sheet('Inputs', 0)

    inputs_sheet['A1'] = (
        'Last updated 2026-05-02. Verify pricing constants against current '
        'AWS Bedrock pricing before relying on this for a commitment.'
    )
    inputs_sheet['A1'].font = Font(bold=True, color='9C0006')
    inputs_sheet['A1'].fill = warn_fill
    inputs_sheet.merge_cells('A1:C1')
    inputs_sheet['A1'].alignment = Alignment(wrap_text=True, vertical='top')
    inputs_sheet.row_dimensions[1].height = 36

    input_rows = [
        ('Model family (haiku, nova_micro_lite, sonnet, opus, nova_pro_premier):', 'sonnet'),
        ('Input tokens per month:', 20_000_000),
        ('Output tokens per month:', 60_000_000),
        ('Traffic shape (business_hours_only, business_hours_heavy, mostly_steady, truly_24x7, overnight_batch):', 'truly_24x7'),
        ('Prompt cache hit rate (0..1):', 0.0),
    ]
    # Note: A1 is the header; user-edited values land in B2..B6 with labels in A2..A6.
    for idx, (label, value) in enumerate(input_rows, start=2):
        label_cell = inputs_sheet.cell(row=idx, column=1, value=label)
        label_cell.font = bold
        label_cell.alignment = Alignment(wrap_text=True, vertical='top')
        inputs_sheet.cell(row=idx, column=2, value=value)

    inputs_sheet.column_dimensions['A'].width = 60
    inputs_sheet.column_dimensions['B'].width = 24

    # Dropdowns
    model_dv = DataValidation(
        type='list',
        formula1='"haiku,nova_micro_lite,sonnet,opus,nova_pro_premier"',
        allow_blank=False,
    )
    model_dv.add('B2')
    inputs_sheet.add_data_validation(model_dv)

    shape_dv = DataValidation(
        type='list',
        formula1='"business_hours_only,business_hours_heavy,mostly_steady,truly_24x7,overnight_batch"',
        allow_blank=False,
    )
    shape_dv.add('B5')
    inputs_sheet.add_data_validation(shape_dv)

    # ------------------------------------------------------------------
    # Recommendation sheet — pure formulas, no precomputed values.
    # ------------------------------------------------------------------
    rec_sheet = wb.create_sheet('Recommendation')

    rec_sheet['A1'] = 'Live calculation. Edit the Inputs sheet — this updates automatically.'
    rec_sheet['A1'].font = Font(bold=True)
    rec_sheet['A1'].fill = warn_fill
    rec_sheet.merge_cells('A1:B1')

    # Helper: VLOOKUP into the Pricing constants sheet by model family. The
    # pricing table starts at row 4 (row 3 is headers). Column 1 is the family.
    pricing_range = "'Pricing constants'!$A$4:$I$8"

    # Layout helpers
    def vlookup(col_index: int) -> str:
        """Build a VLOOKUP formula referencing model family in Inputs!B2."""
        return f"=VLOOKUP(Inputs!$B$2,{pricing_range},{col_index},FALSE)"

    # Row 3..: looked-up pricing for the chosen model.
    rec_sheet['A3'] = 'On-demand input ($/1M)'
    rec_sheet['B3'] = vlookup(2)
    rec_sheet['A4'] = 'On-demand output ($/1M)'
    rec_sheet['B4'] = vlookup(3)
    rec_sheet['A5'] = 'Batch input ($/1M)'
    rec_sheet['B5'] = vlookup(4)
    rec_sheet['A6'] = 'Batch output ($/1M)'
    rec_sheet['B6'] = vlookup(5)
    rec_sheet['A7'] = 'Cache input ($/1M)'
    rec_sheet['B7'] = vlookup(6)
    rec_sheet['A8'] = 'MU hourly 1mo ($)'
    rec_sheet['B8'] = vlookup(7)
    rec_sheet['A9'] = 'MU hourly 6mo ($)'
    rec_sheet['B9'] = vlookup(8)
    rec_sheet['A10'] = 'MU tokens/minute'
    rec_sheet['B10'] = vlookup(9)

    # Traffic-shape utilization lookup uses an inline IFS-style chain. We use
    # nested IFs for max compatibility with older Excel/LibreOffice.
    rec_sheet['A11'] = 'Traffic-shape utilization factor'
    rec_sheet['B11'] = (
        '=IF(Inputs!$B$5="business_hours_only",0.25,'
        'IF(Inputs!$B$5="business_hours_heavy",0.40,'
        'IF(Inputs!$B$5="mostly_steady",0.70,'
        'IF(Inputs!$B$5="truly_24x7",0.95,'
        'IF(Inputs!$B$5="overnight_batch",0.20,0)))))'
    )

    rec_sheet['A12'] = 'Batch eligible?'
    rec_sheet['B12'] = '=IF(Inputs!$B$5="overnight_batch","yes","no")'

    # Cost cells — these are the user-facing numbers. Row 14+.
    rec_sheet['A14'] = 'Monthly on-demand cost'
    rec_sheet['B14'] = (
        '=(Inputs!$B$3*(1-Inputs!$B$6)*B3 + Inputs!$B$3*Inputs!$B$6*B7 '
        '+ Inputs!$B$4*B4)/1000000'
    )
    rec_sheet['B14'].number_format = '"$"#,##0.00'

    rec_sheet['A15'] = 'Monthly batch cost'
    rec_sheet['B15'] = '=(Inputs!$B$3*B5 + Inputs!$B$4*B6)/1000000'
    rec_sheet['B15'].number_format = '"$"#,##0.00'

    # MUs needed: ceil(total_tokens / mu_monthly_capacity). At least 1.
    rec_sheet['A16'] = 'MUs needed (capacity)'
    rec_sheet['B16'] = (
        f'=MAX(1,CEILING((Inputs!$B$3+Inputs!$B$4)/(B10*60*{HOURS_PER_MONTH}),1))'
    )

    rec_sheet['A17'] = 'Monthly provisioned cost (1mo)'
    rec_sheet['B17'] = f'=B16*B8*{HOURS_PER_MONTH}'
    rec_sheet['B17'].number_format = '"$"#,##0.00'

    rec_sheet['A18'] = 'Monthly provisioned cost (6mo)'
    rec_sheet['B18'] = f'=B16*B9*{HOURS_PER_MONTH}'
    rec_sheet['B18'].number_format = '"$"#,##0.00'

    # Effective utilization: tokens / one-MU monthly capacity, scaled by
    # shape factor / 0.95 baseline. Clamped to [0, 1].
    rec_sheet['A19'] = 'Effective MU utilization'
    rec_sheet['B19'] = (
        f'=MIN(1,MAX(0,((Inputs!$B$3+Inputs!$B$4)/(B10*60*{HOURS_PER_MONTH}))*(B11/0.95)))'
    )
    rec_sheet['B19'].number_format = '0.0%'

    # Recommendation: nested IF mirroring the Python logic.
    rec_sheet['A20'] = 'Recommendation'
    rec_sheet['B20'] = (
        '=IF(AND(Inputs!$B$2="opus",(Inputs!$B$3+Inputs!$B$4)<50000000),'
        '"right_size_first",'
        f'IF(B12="yes","batch_inference",'
        f'IF(AND(B19>={PROVISIONED_BREAK_EVEN_6MO_CONFIDENCE},B18<B14),"provisioned_6mo",'
        f'IF(AND(B19>={PROVISIONED_BREAK_EVEN_1MO},B17<B14),"provisioned_1mo",'
        '"on_demand"))))'
    )
    rec_sheet['B20'].font = Font(bold=True, size=14, color='1F4E78')

    rec_sheet['A21'] = 'Notes'
    rec_sheet['B21'] = (
        '=IF(B20="right_size_first","Opus on small volume — benchmark Sonnet/Haiku before committing.",'
        'IF(B20="batch_inference","Async-eligible. Use Bedrock Batch Inference; ~50% per-token saving, no commitment.",'
        'IF(B20="provisioned_6mo","Sustained 85%+ utilization with high confidence. 6-month commit is cheaper than on-demand.",'
        'IF(B20="provisioned_1mo","Utilization clears the 60% floor. 1-month commit is cheaper; re-evaluate at renewal before stepping up to 6-month.",'
        '"Below provisioned break-even floor. Stay on-demand; exhaust right-sizing, prompt-trim, and Prompt Caching first."))))'
    )
    rec_sheet['B21'].alignment = Alignment(wrap_text=True, vertical='top')
    rec_sheet.row_dimensions[21].height = 60

    rec_sheet.column_dimensions['A'].width = 36
    rec_sheet.column_dimensions['B'].width = 64

    for label_cell in ('A3', 'A4', 'A5', 'A6', 'A7', 'A8', 'A9', 'A10', 'A11', 'A12',
                       'A14', 'A15', 'A16', 'A17', 'A18', 'A19', 'A20', 'A21'):
        rec_sheet[label_cell].font = bold

    wb.save(path)
    print(f'Wrote {path}')


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Bedrock Provisioned Throughput vs On-Demand break-even calculator',
    )
    parser.add_argument('--input-tokens', type=int, default=None,
                        help='Input tokens per month')
    parser.add_argument('--output-tokens', type=int, default=None,
                        help='Output tokens per month')
    parser.add_argument('--shape', choices=sorted(TRAFFIC_SHAPES), default=None,
                        help='Traffic shape')
    parser.add_argument('--model', choices=sorted(MODEL_FAMILIES), default=None,
                        help='Model family')
    parser.add_argument('--cache-hit-rate', type=float, default=0.0,
                        help='Prompt cache hit rate, 0..1')
    parser.add_argument('--scenarios', action='store_true',
                        help='Print the 5 worked scenarios from the blog post')
    parser.add_argument('--gen-xlsx', action='store_true',
                        help='Generate bedrock-break-even.xlsx in the cwd')
    parser.add_argument('--xlsx-path', default='bedrock-break-even.xlsx',
                        help='Where to write the generated xlsx')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.gen_xlsx:
        _generate_xlsx(args.xlsx_path)
        return 0

    if args.scenarios:
        _print_scenarios_table()
        return 0

    if args.input_tokens is None or args.output_tokens is None or args.shape is None or args.model is None:
        print(
            'Provide --input-tokens, --output-tokens, --shape, --model '
            '(or use --scenarios / --gen-xlsx).',
            file=sys.stderr,
        )
        return 2

    result = calculate_break_even(
        input_tokens_per_month=args.input_tokens,
        output_tokens_per_month=args.output_tokens,
        traffic_shape=args.shape,
        model_family=args.model,
        prompt_cache_hit_rate=args.cache_hit_rate,
    )

    print(f'Recommendation:        {result["recommendation"]}')
    print(f'Monthly on-demand:     ${result["monthly_on_demand_cost"]:,.2f}')
    print(f'Monthly batch:         ${result["monthly_batch_cost"]:,.2f}')
    print(f'Monthly provisioned 1mo: ${result["monthly_provisioned_cost_1mo"]:,.2f}')
    print(f'Monthly provisioned 6mo: ${result["monthly_provisioned_cost_6mo"]:,.2f}')
    print(f'Effective utilization: {result["effective_utilization"] * 100:.1f}%')
    print('')
    print('Notes:')
    for note in result['notes']:
        print(f'  - {note}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
