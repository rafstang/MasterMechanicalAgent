"""Statistical and edge-case tests for causal impact estimators."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from src.agents.MasterMechanicalAgent.analytics.causal import (
    CausalError,
    check_parallel_trends,
    estimate_did,
    estimate_its,
)
from src.agents.MasterMechanicalAgent.analytics.causal_tool import estimate_change_impact
from src.agents.MasterMechanicalAgent.analytics.data_source import (
    FixtureAnalyticsDataSource,
)
from src.agents.MasterMechanicalAgent.analytics.forecast_tool import (
    set_analytics_data_source,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_hvac"
START = date(2024, 1, 1)
PROMO_START = date(2025, 3, 3)
PROMO_END = date(2025, 5, 25)
WINDOW_END = date(2025, 5, 26)


@pytest.fixture(autouse=True)
def _reset_tool_source() -> Iterator[None]:
    set_analytics_data_source(None)
    yield
    set_analytics_data_source(None)


def _weeks(n: int, start: date = START) -> list[date]:
    return [start + timedelta(days=7 * i) for i in range(n)]


def _seasonal_series(
    n: int,
    *,
    seed: int,
    intercept: float = 40.0,
    trend: float = 0.04,
    season_amp: float = 8.0,
    noise: float = 1.2,
    effect: float = 0.0,
    effect_start: int | None = None,
    extra_pre_slope: float = 0.0,
) -> tuple[list[date], list[float]]:
    rng = np.random.default_rng(seed)
    t = np.arange(n, dtype=np.float64)
    season = season_amp * np.sin(2.0 * np.pi * t / 52.0)
    values = intercept + trend * t + extra_pre_slope * t + season + rng.normal(0.0, noise, n)
    if effect_start is not None and effect != 0.0:
        values[effect_start:] += effect
    return _weeks(n), [float(v) for v in values.tolist()]


def test_its_recovers_injected_level_shift_inside_confidence_interval() -> None:
    weeks, values = _seasonal_series(80, seed=0, effect=6.0, effect_start=40)
    result = estimate_its(weeks, values, weeks[40], metric="job_volume")
    assert result.method == "interrupted_time_series"
    assert result.pre_periods == 40
    assert result.post_periods == 40
    assert result.ci_95_low <= 6.0 <= result.ci_95_high
    assert result.p_value < 0.05
    assert result.relative_lift_pct is not None and result.relative_lift_pct > 0
    assert result.series
    assert {point.period for point in result.series} == {"pre", "post"}
    assert result.assumptions
    assert result.diagnostics.hac_lag is not None


def test_did_recovers_injected_effect_for_panel_and_2x2() -> None:
    weeks, treated = _seasonal_series(
        80, seed=11, intercept=28.0, effect=5.0, effect_start=40
    )
    _control_weeks, control = _seasonal_series(80, seed=12, intercept=30.0)
    panel = estimate_did(weeks, treated, weeks, control, weeks[40], design="panel")
    twobytwo = estimate_did(weeks, treated, weeks, control, weeks[40], design="2x2")
    assert panel.method == "difference_in_differences_panel"
    assert twobytwo.method == "difference_in_differences_2x2"
    assert panel.ci_95_low <= 5.0 <= panel.ci_95_high
    assert twobytwo.ci_95_low <= 5.0 <= twobytwo.ci_95_high
    assert panel.p_value < 0.05
    assert twobytwo.p_value < 0.05
    assert panel.diagnostics.n_bootstrap is not None
    assert panel.series[0].treated is not None
    assert panel.series[0].control is not None


def test_null_effect_its_ci_covers_zero_and_false_positives_stay_tolerable() -> None:
    weeks, values = _seasonal_series(80, seed=21)
    single = estimate_its(weeks, values, weeks[40], metric="job_volume")
    assert single.ci_95_low <= 0.0 <= single.ci_95_high

    false_positives = 0
    trials = 24
    for seed in range(100, 100 + trials):
        trial_weeks, trial_values = _seasonal_series(72, seed=seed, noise=1.4)
        result = estimate_its(
            trial_weeks, trial_values, trial_weeks[36], run_diagnostics=False
        )
        if result.p_value < 0.05:
            false_positives += 1
    assert false_positives / trials <= 0.25


def test_null_effect_did_ci_covers_zero() -> None:
    weeks, treated = _seasonal_series(80, seed=31, intercept=28.0)
    _control_weeks, control = _seasonal_series(80, seed=32, intercept=30.0)
    result = estimate_did(weeks, treated, weeks, control, weeks[40], design="panel")
    assert result.ci_95_low <= 0.0 <= result.ci_95_high


def test_pre_trend_failure_is_detected_for_did() -> None:
    weeks, treated = _seasonal_series(
        80, seed=41, intercept=28.0, extra_pre_slope=0.22, noise=0.4
    )
    _control_weeks, control = _seasonal_series(80, seed=42, intercept=30.0, noise=0.4)
    p_value, diverged, note = check_parallel_trends(
        weeks, treated, control, weeks[40]
    )
    assert p_value is not None and p_value < 0.10
    assert diverged is True
    assert note is not None and "diverged" in note
    result = estimate_did(weeks, treated, weeks, control, weeks[40])
    assert result.diagnostics.pre_trend_diverged is True
    assert any("Pre-trends diverge" in caveat for caveat in result.caveats)


def test_in_time_placebo_flags_a_pre_period_jump() -> None:
    weeks, values = _seasonal_series(80, seed=51, noise=0.7)
    jumped = list(values)
    for idx in range(20, 80):
        jumped[idx] += 7.0
    result = estimate_its(weeks, jumped, weeks[40], metric="job_volume")
    assert result.diagnostics.placebo_flagged is True
    assert result.diagnostics.placebo_p_value is not None
    assert result.diagnostics.placebo_p_value < 0.05
    assert any("placebo flagged" in caveat.lower() for caveat in result.caveats)


def test_small_sample_emits_explicit_caveats() -> None:
    weeks, values = _seasonal_series(9, seed=61, noise=0.8, effect=3.0, effect_start=6)
    result = estimate_its(weeks, values, weeks[6], metric="job_volume")
    assert result.pre_periods == 6
    assert result.post_periods == 3
    assert any("only 6 pre-intervention" in caveat for caveat in result.caveats)
    assert any("only 3 post-intervention" in caveat for caveat in result.caveats)


def test_seasonal_confounding_caveat_on_unadjusted_summer_upswing() -> None:
    n = 80
    weeks = _weeks(n)
    t = np.arange(n, dtype=np.float64)
    rng = np.random.default_rng(71)
    values = 20.0 + 15.0 * np.sin(2.0 * np.pi * (t - 10.0) / 52.0) + rng.normal(0.0, 0.4, n)
    result = estimate_its(
        weeks,
        [float(v) for v in values.tolist()],
        weeks[26],
        intervention_end=weeks[32],
        metric="job_volume",
    )
    assert result.diagnostics.seasonal_confounding_risk is True
    assert any("Seasonal confounding" in caveat for caveat in result.caveats)


def test_invalid_dates_and_short_windows_raise() -> None:
    weeks, values = _seasonal_series(20, seed=81)
    with pytest.raises(CausalError, match="ISO date"):
        estimate_its(weeks, values, "03-03-2025")
    with pytest.raises(CausalError, match="pre-intervention"):
        estimate_its(weeks, values, weeks[1])
    with pytest.raises(CausalError, match="intervention_end"):
        estimate_its(weeks, values, weeks[10], intervention_end=weeks[4])


def test_estimate_change_impact_rejects_invalid_metric_and_date() -> None:
    set_analytics_data_source(FixtureAnalyticsDataSource(FIXTURE_DIR))
    bad_metric = estimate_change_impact("not_a_metric", PROMO_START.isoformat())
    assert bad_metric["ok"] is False
    assert "Unknown metric" in bad_metric["error"]

    bad_date = estimate_change_impact("job_volume", "03-03-2025")
    assert bad_date["ok"] is False
    assert "ISO date" in bad_date["error"]

    missing = estimate_change_impact("job_volume", "")
    assert missing["ok"] is False
    assert "intervention_date" in missing["error"]


def test_estimate_change_impact_its_end_to_end_on_fixtures() -> None:
    set_analytics_data_source(FixtureAnalyticsDataSource(FIXTURE_DIR))
    payload = estimate_change_impact(
        "job_volume",
        PROMO_START.isoformat(),
        intervention_end=PROMO_END.isoformat(),
        start_date=START.isoformat(),
        end_date=WINDOW_END.isoformat(),
    )
    assert payload["ok"] is True
    assert payload["metric"] == "job_volume"
    assert payload["method"] == "interrupted_time_series"
    assert payload["pre_periods"] >= 8
    assert payload["post_periods"] >= 4
    assert payload["ci_95_low"] <= payload["effect_estimate"] <= payload["ci_95_high"]
    assert "diagnostics" in payload
    assert payload["assumptions"]
    assert payload["series"]["actual_vs_counterfactual"]
    assert "95% CI" in payload["summary"]
    first = payload["series"]["actual_vs_counterfactual"][0]
    assert {"date", "actual", "counterfactual", "period"} <= set(first)


def test_estimate_change_impact_auto_selects_did_for_job_type_cohorts() -> None:
    set_analytics_data_source(FixtureAnalyticsDataSource(FIXTURE_DIR))
    payload = estimate_change_impact(
        "revenue",
        PROMO_START.isoformat(),
        intervention_end=PROMO_END.isoformat(),
        start_date=START.isoformat(),
        end_date=WINDOW_END.isoformat(),
        treated_job_type="cooling_maintenance",
        control_job_type="cooling_repair",
    )
    assert payload["ok"] is True
    assert payload["method"] == "difference_in_differences_panel"
    assert payload["treated_job_type"] == "cooling_maintenance"
    assert payload["control_job_type"] == "cooling_repair"
    assert payload["diagnostics"]["pre_trend_p_value"] is not None
    series = payload["series"]["actual_vs_counterfactual"]
    assert series
    assert "treated" in series[0] and "control" in series[0]


def test_estimate_change_impact_did_tag_comparison_on_fixtures() -> None:
    set_analytics_data_source(FixtureAnalyticsDataSource(FIXTURE_DIR))
    payload = estimate_change_impact(
        "job_count",
        PROMO_START.isoformat(),
        method="did_2x2",
        intervention_end=PROMO_END.isoformat(),
        start_date=START.isoformat(),
        end_date=WINDOW_END.isoformat(),
        treated_tag="ac-maintenance",
        control_tag="ac-repair",
    )
    assert payload["ok"] is True
    assert payload["method"] == "difference_in_differences_2x2"
    assert payload["metric"] == "job_volume"


def test_fixture_cohort_weekly_volume_sees_promo_tag() -> None:
    source = FixtureAnalyticsDataSource(FIXTURE_DIR)
    promo_rows = source.weekly_job_volume_by_cohort(
        PROMO_START, WINDOW_END, tag="spring-ac-tuneup-2025"
    )
    assert promo_rows
    assert sum(row["job_count"] for row in promo_rows) > 0
    treated = source.weekly_job_volume_by_cohort(
        START, WINDOW_END, job_type="cooling_maintenance"
    )
    control = source.weekly_job_volume_by_cohort(
        START, WINDOW_END, job_type="cooling_repair"
    )
    assert len(treated) >= 50
    assert len(control) >= 50
