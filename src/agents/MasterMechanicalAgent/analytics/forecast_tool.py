"""ADK tool that forecasts weekly HVAC demand and cash collection."""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from google.adk.tools.function_tool import FunctionTool

from src.agents.MasterMechanicalAgent.analytics.data_source import (
    AnalyticsDataSource,
    BigQueryAnalyticsDataSource,
    FixtureAnalyticsDataSource,
)
from src.agents.MasterMechanicalAgent.analytics.forecasting import (
    ForecastError,
    backtest_weekly,
    forecast_weekly,
    series_from_rows,
    validate_horizon,
)

METRIC_ALIASES = {
    "job_volume": "job_volume",
    "job_count": "job_volume",
    "jobs": "job_volume",
    "revenue_usd": "revenue_usd",
    "revenue": "revenue_usd",
    "revenue_dollars": "revenue_usd",
    "receivables_collected_usd": "receivables_collected_usd",
    "collected_dollars": "receivables_collected_usd",
    "receivables": "receivables_collected_usd",
    "collections": "receivables_collected_usd",
}

_METRIC_LOADERS = {
    "job_volume": ("weekly_job_volume", "job_count"),
    "revenue_usd": ("weekly_revenue", "revenue_dollars"),
    "receivables_collected_usd": ("weekly_receivables", "collected_dollars"),
}

_DATA_SOURCE: AnalyticsDataSource | None = None
_DEFAULT_LOOKBACK_DAYS = 7 * 160


def set_analytics_data_source(source: AnalyticsDataSource | None) -> None:
    """Override the tool data source (tests inject FixtureAnalyticsDataSource)."""
    global _DATA_SOURCE
    _DATA_SOURCE = source


def get_analytics_data_source() -> AnalyticsDataSource:
    """Return the injected source, or build one from environment config."""
    if _DATA_SOURCE is not None:
        return _DATA_SOURCE
    mode = (os.environ.get("ANALYTICS_DATA_SOURCE") or "").strip().lower()
    if mode in {"fixture", "fixtures", "synthetic"}:
        fixture_dir = (os.environ.get("ANALYTICS_FIXTURE_DIR") or "").strip()
        path = Path(fixture_dir) if fixture_dir else None
        return FixtureAnalyticsDataSource(path)
    if mode in {"", "bigquery", "bq"}:
        return BigQueryAnalyticsDataSource()
    raise ForecastError(
        "ANALYTICS_DATA_SOURCE must be 'fixture' or 'bigquery' when set"
    )


def resolve_metric(metric: str) -> str:
    key = str(metric or "").strip().lower()
    try:
        return METRIC_ALIASES[key]
    except KeyError as exc:
        allowed = ", ".join(sorted({*METRIC_ALIASES.values()}))
        raise ForecastError(
            f"Unknown metric {metric!r}. Use one of: {allowed}."
        ) from exc


def _parse_optional_date(value: str | date | None, field: str) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise ForecastError(f"{field} must be an ISO date (YYYY-MM-DD)") from exc


def _load_rows(
    source: AnalyticsDataSource,
    metric: str,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    loader_name, _value_key = _METRIC_LOADERS[metric]
    loader = getattr(source, loader_name)
    if metric == "receivables_collected_usd":
        as_of = end_date - timedelta(days=1)
        return list(loader(start_date, end_date, as_of))
    return list(loader(start_date, end_date))


def _drop_incomplete_trailing_week(
    weeks: list[date],
    values: list[float],
    end_date: date,
) -> tuple[list[date], list[float], str | None]:
    if not weeks:
        return weeks, values, None
    last = weeks[-1]
    if last + timedelta(days=7) > end_date:
        return weeks[:-1], values[:-1], (
            f"Dropped incomplete trailing week starting {last.isoformat()}."
        )
    return weeks, values, None


def _summary(
    metric: str,
    forecast_payload: dict[str, Any],
    backtest_payload: dict[str, Any] | None,
) -> str:
    points = forecast_payload["forecasts"]
    first = points[0]
    last = points[-1]
    horizon = forecast_payload["horizon_weeks"]
    text = (
        f"{metric} {horizon}-week forecast via {forecast_payload['method']}: "
        f"week of {first['date']} point {first['point']} "
        f"(80% {first['lo_80']}–{first['hi_80']}, 95% {first['lo_95']}–{first['hi_95']}); "
        f"week of {last['date']} point {last['point']}."
    )
    if backtest_payload and backtest_payload.get("model", {}).get("n_forecasts"):
        model = backtest_payload["model"]
        baseline = backtest_payload["baseline"]
        reduction = backtest_payload.get("mape_reduction_pct")
        text += (
            f" Rolling-origin MAPE {model['mape']:.3f} vs seasonal-naive "
            f"{baseline['mape']:.3f}"
            if model.get("mape") is not None and baseline.get("mape") is not None
            else f" Rolling-origin sMAPE {model['smape']:.3f} vs seasonal-naive {baseline['smape']:.3f}"
        )
        if reduction is not None:
            text += f" ({reduction:.1f}% MAPE reduction)."
        else:
            text += "."
        text += (
            f" Empirical coverage 80%={model['coverage_80']:.2f}, "
            f"95%={model['coverage_95']:.2f}."
        )
    return text


def forecast_demand(
    metric: str,
    horizon_weeks: int = 4,
    start_date: str | None = None,
    end_date: str | None = None,
    include_backtest: bool = True,
) -> dict[str, Any]:
    """Forecast weekly job volume, revenue, or receivables collections.

    Returns point forecasts with 80% and 95% prediction intervals, optional
    rolling-origin backtest metrics versus a seasonal-naive baseline, caveats,
    and a chart-ready series of history plus forecast bands.
    """
    try:
        canonical = resolve_metric(metric)
        horizon = validate_horizon(int(horizon_weeks))
        parsed_end = _parse_optional_date(end_date, "end_date") or (
            date.today() + timedelta(days=1)
        )
        parsed_start = _parse_optional_date(start_date, "start_date") or (
            parsed_end - timedelta(days=_DEFAULT_LOOKBACK_DAYS)
        )
        if parsed_start >= parsed_end:
            raise ForecastError("start_date must be before end_date")

        source = get_analytics_data_source()
        rows = _load_rows(source, canonical, parsed_start, parsed_end)
        if not rows:
            raise ForecastError(
                f"No weekly history found for {canonical} between "
                f"{parsed_start.isoformat()} and {parsed_end.isoformat()}."
            )
        _loader, value_key = _METRIC_LOADERS[canonical]
        series = series_from_rows(rows, value_key)
        weeks = list(series.weeks)
        values = [float(v) for v in series.values.tolist()]
        weeks, values, incomplete_note = _drop_incomplete_trailing_week(
            weeks, values, parsed_end
        )
        if len(weeks) < 1:
            raise ForecastError("No complete weeks remain after dropping a partial week")

        forecast = forecast_weekly(
            weeks, values, horizon_weeks=horizon, metric=canonical
        )
        caveats = list(forecast.caveats)
        if incomplete_note:
            caveats.append(incomplete_note)

        backtest_payload: dict[str, Any] | None = None
        if include_backtest:
            backtest = backtest_weekly(
                weeks, values, horizon_weeks=horizon, metric=canonical
            )
            backtest_payload = backtest.to_dict()
            caveats.extend(backtest.caveats)

        unique_caveats = list(dict.fromkeys(caveats))
        forecast_payload = forecast.to_dict()
        historical = [
            {"date": week.isoformat(), "value": round(float(value), 4)}
            for week, value in zip(weeks, values, strict=True)
        ]
        payload = {
            "ok": True,
            "metric": canonical,
            "method": forecast.method,
            "horizon_weeks": horizon,
            "sample_size_weeks": forecast.sample_size_weeks,
            "summary": "",
            "forecasts": forecast_payload["forecasts"],
            "intervals": {
                "level_80": [
                    {
                        "date": point["date"],
                        "lo": point["lo_80"],
                        "hi": point["hi_80"],
                    }
                    for point in forecast_payload["forecasts"]
                ],
                "level_95": [
                    {
                        "date": point["date"],
                        "lo": point["lo_95"],
                        "hi": point["hi_95"],
                    }
                    for point in forecast_payload["forecasts"]
                ],
            },
            "backtest": backtest_payload,
            "caveats": unique_caveats,
            "history_start": weeks[0].isoformat(),
            "history_end": weeks[-1].isoformat(),
            "series": {
                "historical": historical,
                "forecast": forecast_payload["forecasts"],
            },
        }
        payload["summary"] = _summary(canonical, forecast_payload, backtest_payload)
        return payload
    except (ForecastError, ValueError, TypeError) as exc:
        return {
            "ok": False,
            "error": str(exc),
            "metric": metric,
            "horizon_weeks": horizon_weeks,
            "caveats": [str(exc)],
        }


FORECAST_DEMAND_TOOL = FunctionTool(forecast_demand)
