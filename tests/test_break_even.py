"""Tests for the 5 worked scenarios from the FactualMinds blog post.

Run: `pytest -q` from the repo root, or `make test`.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / 'bedrock-break-even.py'

# The script filename has a hyphen, so import via importlib.
spec = importlib.util.spec_from_file_location('bedrock_break_even', SCRIPT_PATH)
assert spec and spec.loader
bbe = importlib.util.module_from_spec(spec)
sys.modules['bedrock_break_even'] = bbe
spec.loader.exec_module(bbe)


def test_all_blog_scenarios_resolve_to_expected_recommendation() -> None:
    failures: list[str] = []
    for scenario in bbe.SCENARIOS:
        result = bbe.calculate_break_even(**scenario['kwargs'])
        if result['recommendation'] != scenario['expected_recommendation']:
            failures.append(
                f'{scenario["name"]}: '
                f'expected {scenario["expected_recommendation"]!r}, '
                f'got {result["recommendation"]!r} '
                f'(util {result["effective_utilization"] * 100:.1f}%, '
                f'on_demand=${result["monthly_on_demand_cost"]:.0f}, '
                f'batch=${result["monthly_batch_cost"]:.0f}, '
                f'prov1mo=${result["monthly_provisioned_cost_1mo"]:.0f}, '
                f'prov6mo=${result["monthly_provisioned_cost_6mo"]:.0f})'
            )

    assert not failures, '\n'.join(failures)


def test_scenario_1_haiku_business_hours_stays_on_demand() -> None:
    result = bbe.calculate_break_even(
        input_tokens_per_month=9_000_000,
        output_tokens_per_month=3_000_000,
        traffic_shape='business_hours_only',
        model_family='haiku',
    )
    assert result['recommendation'] == 'on_demand'


def test_scenario_2_sonnet_24x7_picks_provisioned_1mo() -> None:
    result = bbe.calculate_break_even(
        input_tokens_per_month=20_000_000,
        output_tokens_per_month=60_000_000,
        traffic_shape='truly_24x7',
        model_family='sonnet',
    )
    assert result['recommendation'] == 'provisioned_1mo'


def test_scenario_3_sonnet_steady_high_volume_picks_provisioned_6mo() -> None:
    result = bbe.calculate_break_even(
        input_tokens_per_month=100_000_000,
        output_tokens_per_month=250_000_000,
        traffic_shape='truly_24x7',
        model_family='sonnet',
        prompt_cache_hit_rate=0.4,
    )
    assert result['recommendation'] == 'provisioned_6mo'


def test_scenario_4_overnight_batch_picks_batch_inference() -> None:
    result = bbe.calculate_break_even(
        input_tokens_per_month=150_000_000,
        output_tokens_per_month=50_000_000,
        traffic_shape='overnight_batch',
        model_family='sonnet',
    )
    assert result['recommendation'] == 'batch_inference'


def test_scenario_5_modest_volume_recommends_on_demand_not_blind_commit() -> None:
    """Per the post: at 30M tokens/mo on a custom Haiku model, prefer
    re-evaluation against RAG + on-demand rather than blind commitment."""
    result = bbe.calculate_break_even(
        input_tokens_per_month=22_000_000,
        output_tokens_per_month=8_000_000,
        traffic_shape='mostly_steady',
        model_family='haiku',
    )
    assert result['recommendation'] == 'on_demand'


def test_invalid_model_raises() -> None:
    import pytest

    with pytest.raises(ValueError):
        bbe.calculate_break_even(
            input_tokens_per_month=1_000_000,
            output_tokens_per_month=500_000,
            traffic_shape='mostly_steady',
            model_family='not_a_model',
        )


def test_invalid_shape_raises() -> None:
    import pytest

    with pytest.raises(ValueError):
        bbe.calculate_break_even(
            input_tokens_per_month=1_000_000,
            output_tokens_per_month=500_000,
            traffic_shape='not_a_shape',
            model_family='haiku',
        )


def test_cache_hit_rate_reduces_on_demand_cost() -> None:
    no_cache = bbe.calculate_break_even(
        input_tokens_per_month=100_000_000,
        output_tokens_per_month=10_000_000,
        traffic_shape='mostly_steady',
        model_family='sonnet',
    )
    with_cache = bbe.calculate_break_even(
        input_tokens_per_month=100_000_000,
        output_tokens_per_month=10_000_000,
        traffic_shape='mostly_steady',
        model_family='sonnet',
        prompt_cache_hit_rate=0.8,
    )
    assert with_cache['monthly_on_demand_cost'] < no_cache['monthly_on_demand_cost']


def test_opus_low_volume_recommends_right_size_first() -> None:
    result = bbe.calculate_break_even(
        input_tokens_per_month=5_000_000,
        output_tokens_per_month=1_000_000,
        traffic_shape='mostly_steady',
        model_family='opus',
    )
    assert result['recommendation'] == 'right_size_first'
