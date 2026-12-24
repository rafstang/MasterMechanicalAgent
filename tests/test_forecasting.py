"""Statistical and edge-case tests for weekly demand forecasting."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.agents.MasterMechanicalAgent.analytics.data_source import (
    FixtureAnalyticsDataSource,
)
from src.agents.MasterMechanicalAgent.analytics.forecast_tool import (
    forecast_demand,
    set_analytics_data_source,
)
from src.agents.MasterMechanicalAgent.analytics.forecasting import (
    ForecastError,
    align_weekly_series,
    backtest_weekly,
    forecast_weekly,
    series_from_rows,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_hvac"
START = date(2024, 1, 1)
END = date(2026, 12, 21)
AS_OF = date(2026, 12, 20)

METRICS = ("job_volume", "revenue_usd", "receivables_collected_usd")


@pytest.fixture(autouse=True)
def _reset_tool_source() -> Iterator[None]:
    set_analytics_data_source(None)
    yield
    set_analytics_data_source(None)


def _fixture_series(metric: str) -> tuple[list[date], list[float]]:
    source = FixtureAnalyticsDataSource(FIXTURE_DIR)
    loaders = {
        "job_volume": (source.weekly_job_volume(START, END), "job_count"),
        "revenue_usd": (source.weekly_revenue(START, END), "revenue_dollars"),
        "receivables_collected_usd": (
            source.weekly_receivables(START, END, AS_OF),
            "collected_dollars",
        ),
    }
    rows, key = loaders[metric]
    series = series_from_rows(rows, key)
    return list(series.weeks), [float(v) for v in series.values.tolist()]


def _assert_interval_order(point: object) -> None:
    lo_95 = float(point.lo_95)  # type: ignore[attr-defined]
    lo_80 = float(point.lo_80)  # type: ignore[attr-defined]
    mid = float(point.point)  # type: ignore[attr-defined]
    hi_80 = float(point.hi_80)  # type: ignore[attr-defined]
    hi_95 = float(point.hi_95)  # type: ignore[attr-defined]
    assert 0.0 <= lo_95 <= lo_80 <= mid <= hi_80 <= hi_95


@pytest.mark.parametrize("metric", METRICS)
def test_fixture_forecast_beats_seasonal_naive_baseline(metric: str) -> None:
    weeks, values = _fixture_series(metric)
    result = backtest_weekly(weeks, values, horizon_weeks=4, metric=metric)
    assert result.n_origins >= 20
    assert result.model.mape is not None
    assert result.baseline.mape is not None
    assert result.model.mape < result.baseline.mape
    assert result.model.smape < result.baseline.smape
    assert result.skill_score is not None and result.skill_score > 0
    assert result.mape_reduction_pct is not None and result.mape_reduction_pct > 0
    assert result.smape_reduction_pct is not None and result.smape_reduction_pct > 0


@pytest.mark.parametrize("metric", METRICS)
def test_fixture_interval_coverage_is_within_sensible_bounds(metric: str) -> None:
    weeks, values = _fixture_series(metric)
    result = backtest_weekly(weeks, values, horizon_weeks=4, metric=metric)
    assert 0.65 <= result.model.coverage_80 <= 0.95
    assert 0.85 <= result.model.coverage_95 <= 1.0
    assert result.model.coverage_95 >= result.model.coverage_80


@pytest.mark.parametrize("metric", METRICS)
def test_prediction_intervals_are_ordered_and_widen_with_horizon(metric: str) -> None:
    weeks, values = _fixture_series(metric)
    short = forecast_weekly(weeks, values, horizon_weeks=2, metric=metric)
    long = forecast_weekly(weeks, values, horizon_weeks=8, metric=metric)
    for point in (*short.forecasts, *long.forecasts):
        _assert_interval_order(point)
    short_width = short.forecasts[-1].hi_95 - short.forecasts[-1].lo_95
    long_width = long.forecasts[-1].hi_95 - long.forecasts[-1].lo_95
    first_width = long.forecasts[0].hi_95 - long.forecasts[0].lo_95
    last_width = long.forecasts[-1].hi_95 - long.forecasts[-1].lo_95
    assert last_width >= first_width
    assert long_width >= short_width


def test_short_history_returns_caveats_and_degraded_method() -> None:
    start = date(2026, 1, 5)
    weeks = [start + timedelta(days=7 * i) for i in range(10)]
    values = [20.0 + (i % 3) for i in range(10)]
    forecast = forecast_weekly(weeks, values, horizon_weeks=4, metric="job_volume")
    assert forecast.method == "linear_trend"
    assert forecast.sample_size_weeks == 10
    assert any("Short history" in caveat for caveat in forecast.caveats)
    backtest = backtest_weekly(weeks, values, horizon_weeks=2, metric="job_volume")
    assert any("seasonal backtesting is degraded" in caveat for caveat in backtest.caveats)
    for point in forecast.forecasts:
        _assert_interval_order(point)


def test_very_short_history_uses_mean_and_backtest_caveat() -> None:
    weeks = [date(2026, 6, 1), date(2026, 6, 8)]
    values = [12.0, 15.0]
    forecast = forecast_weekly(weeks, values, horizon_weeks=2, metric="job_volume")
    assert forecast.method == "historical_mean"
    assert any("historical mean" in caveat for caveat in forecast.caveats)
    backtest = backtest_weekly(weeks, values, horizon_weeks=2, metric="job_volume")
    assert backtest.n_origins == 0
    assert any("Not enough history" in caveat for caveat in backtest.caveats)


def test_zero_variance_series_collapses_intervals_with_caveat() -> None:
    start = date(2025, 1, 6)
    weeks = [start + timedelta(days=7 * i) for i in range(20)]
    values = [18.0] * 20
    forecast = forecast_weekly(weeks, values, horizon_weeks=3, metric="job_volume")
    assert any("Zero variance" in caveat for caveat in forecast.caveats)
    for point in forecast.forecasts:
        _assert_interval_order(point)
        assert point.point == pytest.approx(18.0)
        assert point.hi_95 - point.lo_95 == pytest.approx(0.0)


def test_missing_weeks_are_filled_and_caveated() -> None:
    weeks = [date(2026, 1, 5), date(2026, 1, 19), date(2026, 1, 26)]
    values = [10.0, 14.0, 11.0]
    aligned = align_weekly_series(weeks, values)
    assert aligned.missing_weeks == 1
    assert aligned.values.tolist() == [10.0, 0.0, 14.0, 11.0]
    forecast = forecast_weekly(weeks, values, horizon_weeks=2, metric="job_volume")
    assert any("missing week" in caveat for caveat in forecast.caveats)


def test_invalid_metric_and_horizon_return_validation_errors() -> None:
    set_analytics_data_source(FixtureAnalyticsDataSource(FIXTURE_DIR))
    bad_metric = forecast_demand("not_a_metric", horizon_weeks=4)
    assert bad_metric["ok"] is False
    assert "Unknown metric" in bad_metric["error"]

    bad_horizon = forecast_demand("job_volume", horizon_weeks=0)
    assert bad_horizon["ok"] is False
    assert "horizon_weeks" in bad_horizon["error"]

    with pytest.raises(ForecastError):
        forecast_weekly([date(2026, 1, 5)], [1.0], horizon_weeks=13)


def test_forecast_demand_tool_end_to_end_on_fixtures() -> None:
    set_analytics_data_source(FixtureAnalyticsDataSource(FIXTURE_DIR))
    payload = forecast_demand(
        "revenue_usd",
        horizon_weeks=4,
        start_date=START.isoformat(),
        end_date=END.isoformat(),
    )
    assert payload["ok"] is True
    assert payload["metric"] == "revenue_usd"
    assert payload["method"] == "seasonal_fourier_trend"
    assert payload["horizon_weeks"] == 4
    assert payload["sample_size_weeks"] >= 104
    assert len(payload["forecasts"]) == 4
    assert payload["series"]["historical"]
    assert len(payload["series"]["forecast"]) == 4
    assert payload["backtest"]["model"]["mape"] < payload["backtest"]["baseline"]["mape"]
    assert "MAPE" in payload["summary"]
    for point in payload["forecasts"]:
        assert 0.0 <= point["lo_95"] <= point["lo_80"] <= point["point"]
        assert point["point"] <= point["hi_80"] <= point["hi_95"]
    for band in payload["series"]["forecast"]:
        assert {"date", "point", "lo_80", "hi_80", "lo_95", "hi_95"} <= set(band)


def test_forecast_demand_accepts_metric_aliases() -> None:
    set_analytics_data_source(FixtureAnalyticsDataSource(FIXTURE_DIR))
    payload = forecast_demand(
        "collected_dollars",
        horizon_weeks=3,
        start_date=START.isoformat(),
        end_date=END.isoformat(),
        include_backtest=False,
    )
    assert payload["ok"] is True
    assert payload["metric"] == "receivables_collected_usd"
    assert payload["backtest"] is None
    assert len(payload["forecasts"]) == 3


def test_history_under_sixty_weeks_adds_seasonal_backtest_caveat() -> None:
    start = date(2025, 6, 2)
    weeks = [start + timedelta(days=7 * i) for i in range(40)]
    values = [30.0 + 8.0 * ((i % 12) / 12.0) for i in range(40)]
    backtest = backtest_weekly(weeks, values, horizon_weeks=4, metric="job_volume")
    assert any("< 60" in caveat for caveat in backtest.caveats)
    assert backtest.baseline_method == "last_4_week_mean"
