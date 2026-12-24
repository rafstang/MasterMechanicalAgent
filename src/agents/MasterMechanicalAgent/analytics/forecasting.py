"""Weekly seasonal + trend forecasts with prediction intervals.

The model is ordinary least squares on a linear trend plus Fourier harmonics
for 52-week HVAC seasonality. Prediction intervals use residual scale and
Student-t critical values, then clamp at zero for counts and dollars.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.stats import t as student_t

SEASONAL_PERIOD_WEEKS = 52
DEFAULT_HARMONICS = 3
MIN_HORIZON_WEEKS = 1
MAX_HORIZON_WEEKS = 12
MIN_WEEKS_FOR_TREND = 4
MIN_WEEKS_FOR_SEASONAL = 16
SHORT_HISTORY_WEEKS = 16
FULL_SEASONAL_HISTORY_WEEKS = 60
HIGH_VARIANCE_CV = 0.45
WIDE_INTERVAL_RATIO = 1.25

METHOD_SEASONAL_TREND = "seasonal_fourier_trend"
METHOD_TREND = "linear_trend"
METHOD_MEAN = "historical_mean"

FloatArray = NDArray[np.float64]


class ForecastError(ValueError):
    """Raised when a forecast cannot be produced from the given inputs."""


@dataclass(frozen=True)
class ForecastPoint:
    """One weekly point forecast with nested prediction intervals."""

    date: str
    point: float
    lo_80: float
    hi_80: float
    lo_95: float
    hi_95: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ForecastResult:
    """Typed forecast payload for tools, tests, and later chart rendering."""

    metric: str
    method: str
    horizon_weeks: int
    sample_size_weeks: int
    forecasts: tuple[ForecastPoint, ...]
    caveats: tuple[str, ...]
    history_start: str | None = None
    history_end: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "method": self.method,
            "horizon_weeks": self.horizon_weeks,
            "sample_size_weeks": self.sample_size_weeks,
            "forecasts": [point.to_dict() for point in self.forecasts],
            "caveats": list(self.caveats),
            "history_start": self.history_start,
            "history_end": self.history_end,
        }


@dataclass(frozen=True)
class AccuracyMetrics:
    """Point-forecast error and empirical interval coverage."""

    mape: float | None
    smape: float
    mae: float
    coverage_80: float
    coverage_95: float
    n_forecasts: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BacktestResult:
    """Rolling-origin comparison against a seasonal-naive baseline."""

    metric: str
    method: str
    baseline_method: str
    horizon_weeks: int
    n_origins: int
    model: AccuracyMetrics
    baseline: AccuracyMetrics
    skill_score: float | None
    mape_reduction_pct: float | None
    smape_reduction_pct: float | None
    caveats: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "method": self.method,
            "baseline_method": self.baseline_method,
            "horizon_weeks": self.horizon_weeks,
            "n_origins": self.n_origins,
            "model": self.model.to_dict(),
            "baseline": self.baseline.to_dict(),
            "skill_score": self.skill_score,
            "mape_reduction_pct": self.mape_reduction_pct,
            "smape_reduction_pct": self.smape_reduction_pct,
            "caveats": list(self.caveats),
        }


@dataclass(frozen=True)
class WeeklySeries:
    """Complete Monday-start weekly series with gap filling applied."""

    weeks: tuple[date, ...]
    values: FloatArray
    missing_weeks: int
    caveats: tuple[str, ...]


def week_start(day: date) -> date:
    """Return the Monday on or before ``day``."""
    return day - timedelta(days=day.weekday())


def parse_week(value: date | str) -> date:
    if isinstance(value, date):
        return week_start(value)
    return week_start(date.fromisoformat(str(value)[:10]))


def validate_horizon(horizon_weeks: int) -> int:
    if not isinstance(horizon_weeks, int) or isinstance(horizon_weeks, bool):
        raise ForecastError("horizon_weeks must be an integer between 1 and 12")
    if horizon_weeks < MIN_HORIZON_WEEKS or horizon_weeks > MAX_HORIZON_WEEKS:
        raise ForecastError(
            f"horizon_weeks must be between {MIN_HORIZON_WEEKS} and {MAX_HORIZON_WEEKS}"
        )
    return horizon_weeks


def align_weekly_series(
    weeks: Sequence[date | str],
    values: Sequence[float],
) -> WeeklySeries:
    """Sort, deduplicate, and fill missing weeks with zeros."""
    if len(weeks) != len(values):
        raise ForecastError("weeks and values must have the same length")
    if not weeks:
        raise ForecastError("at least one weekly observation is required")

    observed: dict[date, float] = {}
    for raw_week, raw_value in zip(weeks, values, strict=True):
        week = parse_week(raw_week)
        number = float(raw_value)
        if not np.isfinite(number):
            raise ForecastError("weekly values must be finite numbers")
        observed[week] = number

    start = min(observed)
    end = max(observed)
    filled_weeks: list[date] = []
    filled_values: list[float] = []
    missing = 0
    cursor = start
    while cursor <= end:
        filled_weeks.append(cursor)
        if cursor in observed:
            filled_values.append(observed[cursor])
        else:
            filled_values.append(0.0)
            missing += 1
        cursor += timedelta(days=7)

    caveats: list[str] = []
    if missing:
        caveats.append(
            f"{missing} missing week(s) were filled with 0 before fitting the model."
        )
    array = np.asarray(filled_values, dtype=np.float64)
    return WeeklySeries(
        weeks=tuple(filled_weeks),
        values=array,
        missing_weeks=missing,
        caveats=tuple(caveats),
    )


def series_from_rows(
    rows: Sequence[Mapping[str, Any]],
    value_key: str,
    week_key: str = "week_start",
) -> WeeklySeries:
    weeks = [parse_week(str(row[week_key])) for row in rows]
    values = [float(row[value_key]) for row in rows]
    return align_weekly_series(weeks, values)


def _n_harmonics(n_obs: int) -> int:
    # Keep the design matrix well below the sample size.
    max_harmonics = max(1, (n_obs - 3) // 4)
    return int(min(DEFAULT_HARMONICS, max_harmonics))


def _design_matrix(
    time_index: FloatArray,
    *,
    include_trend: bool,
    harmonics: int,
) -> FloatArray:
    columns: list[FloatArray] = [np.ones(time_index.shape[0], dtype=np.float64)]
    if include_trend:
        columns.append(time_index.astype(np.float64, copy=False))
    for harmonic in range(1, harmonics + 1):
        angle = 2.0 * np.pi * harmonic * time_index / SEASONAL_PERIOD_WEEKS
        columns.append(np.sin(angle))
        columns.append(np.cos(angle))
    return np.column_stack(columns)


def _choose_method(n_obs: int) -> tuple[str, bool, int]:
    if n_obs < MIN_WEEKS_FOR_TREND:
        return METHOD_MEAN, False, 0
    if n_obs < MIN_WEEKS_FOR_SEASONAL:
        return METHOD_TREND, True, 0
    return METHOD_SEASONAL_TREND, True, _n_harmonics(n_obs)


def _fit_ols(
    design: FloatArray, values: FloatArray
) -> tuple[FloatArray, FloatArray, float, int]:
    coef, *_ = np.linalg.lstsq(design, values, rcond=None)
    fitted = design @ coef
    residuals = values - fitted
    n_obs, n_params = design.shape
    dof = max(n_obs - n_params, 1)
    sigma = float(np.sqrt(np.sum(residuals**2) / dof))
    return coef, residuals, sigma, dof


def _prediction_se(
    design_train: FloatArray,
    design_future: FloatArray,
    sigma: float,
    horizon_step: int,
) -> float:
    gram = design_train.T @ design_train
    try:
        gram_inv = np.linalg.pinv(gram)
    except np.linalg.LinAlgError:
        gram_inv = np.eye(gram.shape[0], dtype=np.float64)
    leverage = float(design_future @ gram_inv @ design_future)
    # Mild horizon inflation so intervals widen as the forecast moves out.
    horizon_scale = float(np.sqrt(1.0 + 0.08 * max(horizon_step - 1, 0)))
    return float(sigma * np.sqrt(max(1.0 + leverage, 1.0)) * horizon_scale)


def _clamp_interval(
    point: float, lo_80: float, hi_80: float, lo_95: float, hi_95: float
) -> ForecastPoint:
    point = max(0.0, point)
    lo_80 = max(0.0, lo_80)
    hi_80 = max(0.0, hi_80)
    lo_95 = max(0.0, lo_95)
    hi_95 = max(0.0, hi_95)
    lo_80 = min(lo_80, point)
    hi_80 = max(hi_80, point)
    lo_95 = min(lo_95, lo_80)
    hi_95 = max(hi_95, hi_80)
    return ForecastPoint(
        date="",
        point=round(point, 4),
        lo_80=round(lo_80, 4),
        hi_80=round(hi_80, 4),
        lo_95=round(lo_95, 4),
        hi_95=round(hi_95, 4),
    )


def _history_caveats(values: FloatArray, forecasts: Sequence[ForecastPoint]) -> list[str]:
    caveats: list[str] = []
    n_obs = int(values.shape[0])
    if n_obs < SHORT_HISTORY_WEEKS:
        caveats.append(
            f"Short history: only {n_obs} week(s) available; seasonal terms are limited or omitted."
        )
    elif n_obs < FULL_SEASONAL_HISTORY_WEEKS:
        caveats.append(
            f"History covers {n_obs} weeks, which is less than a full extra seasonal cycle "
            f"({FULL_SEASONAL_HISTORY_WEEKS} weeks)."
        )
    mean = float(np.mean(values)) if n_obs else 0.0
    std = float(np.std(values, ddof=1)) if n_obs > 1 else 0.0
    if mean > 0 and std / mean >= HIGH_VARIANCE_CV:
        caveats.append(
            "High variance: the weekly series coefficient of variation is elevated, "
            "so point forecasts are less precise."
        )
    if n_obs > 1 and std == 0.0:
        caveats.append(
            "Zero variance: the historical series is constant, so intervals collapse toward the mean."
        )
    if forecasts:
        last = forecasts[-1]
        width_95 = last.hi_95 - last.lo_95
        scale = max(abs(last.point), mean, 1.0)
        if width_95 / scale >= WIDE_INTERVAL_RATIO:
            caveats.append(
                "Wide intervals: the 95% prediction band is large relative to the forecast level."
            )
    return caveats


def forecast_weekly(
    weeks: Sequence[date | str],
    values: Sequence[float],
    *,
    horizon_weeks: int = 4,
    metric: str = "job_volume",
) -> ForecastResult:
    """Fit a seasonal + trend model and return point forecasts with intervals."""
    horizon = validate_horizon(horizon_weeks)
    series = align_weekly_series(weeks, values)
    y = series.values
    n_obs = int(y.shape[0])
    method, include_trend, harmonics = _choose_method(n_obs)
    time_index = np.arange(n_obs, dtype=np.float64)
    caveats = list(series.caveats)

    if method == METHOD_MEAN:
        caveats.append(
            "Fewer than 4 weeks of history; using the historical mean instead of a trend model."
        )
        level = float(np.mean(y))
        sigma = float(np.std(y, ddof=1)) if n_obs > 1 else max(abs(level) * 0.25, 1.0)
        dof = max(n_obs - 1, 1)
        coef = np.array([level], dtype=np.float64)
        design = np.ones((n_obs, 1), dtype=np.float64)
    else:
        design = _design_matrix(
            time_index, include_trend=include_trend, harmonics=harmonics
        )
        coef, _residuals, sigma, dof = _fit_ols(design, y)

    t_80 = float(student_t.ppf(0.90, dof))
    t_95 = float(student_t.ppf(0.975, dof))
    last_week = series.weeks[-1]
    points: list[ForecastPoint] = []
    for step in range(1, horizon + 1):
        future_t = np.array([n_obs - 1 + step], dtype=np.float64)
        if method == METHOD_MEAN:
            yhat = float(coef[0])
            se = sigma * float(np.sqrt(1.0 + 1.0 / max(n_obs, 1))) * float(
                np.sqrt(1.0 + 0.08 * (step - 1))
            )
        else:
            future_row = _design_matrix(
                future_t, include_trend=include_trend, harmonics=harmonics
            )[0]
            yhat = float(future_row @ coef)
            se = _prediction_se(design, future_row, sigma, step)
        raw = _clamp_interval(
            yhat,
            yhat - t_80 * se,
            yhat + t_80 * se,
            yhat - t_95 * se,
            yhat + t_95 * se,
        )
        forecast_date = last_week + timedelta(days=7 * step)
        points.append(
            ForecastPoint(
                date=forecast_date.isoformat(),
                point=raw.point,
                lo_80=raw.lo_80,
                hi_80=raw.hi_80,
                lo_95=raw.lo_95,
                hi_95=raw.hi_95,
            )
        )

    caveats.extend(_history_caveats(y, points))
    # Preserve insertion order while dropping duplicates.
    unique_caveats = tuple(dict.fromkeys(caveats))
    return ForecastResult(
        metric=metric,
        method=method,
        horizon_weeks=horizon,
        sample_size_weeks=n_obs,
        forecasts=tuple(points),
        caveats=unique_caveats,
        history_start=series.weeks[0].isoformat(),
        history_end=series.weeks[-1].isoformat(),
    )


def _mape(actual: FloatArray, predicted: FloatArray) -> float | None:
    mask = np.abs(actual) > 1e-9
    if not np.any(mask):
        return None
    return float(np.mean(np.abs(actual[mask] - predicted[mask]) / np.abs(actual[mask])))


def _smape(actual: FloatArray, predicted: FloatArray) -> float:
    denom = np.abs(actual) + np.abs(predicted)
    scores = np.zeros_like(denom)
    nonzero = denom > 1e-9
    scores[nonzero] = 2.0 * np.abs(actual[nonzero] - predicted[nonzero]) / denom[nonzero]
    return float(np.mean(scores)) if scores.size else 0.0


def _mae(actual: FloatArray, predicted: FloatArray) -> float:
    if actual.size == 0:
        return 0.0
    return float(np.mean(np.abs(actual - predicted)))


def _coverage(actual: FloatArray, lower: FloatArray, upper: FloatArray) -> float:
    if actual.size == 0:
        return 0.0
    inside = (actual >= lower) & (actual <= upper)
    return float(np.mean(inside.astype(np.float64)))


def _pct_reduction(baseline: float | None, model: float | None) -> float | None:
    if baseline is None or model is None or baseline <= 1e-12:
        return None
    return float(100.0 * (baseline - model) / baseline)


def seasonal_naive_forecast(
    weeks: Sequence[date | str],
    values: Sequence[float],
    *,
    horizon_weeks: int = 4,
    metric: str = "job_volume",
) -> ForecastResult:
    """Same-week-last-year forecast, with a last-4-week mean fallback."""
    horizon = validate_horizon(horizon_weeks)
    series = align_weekly_series(weeks, values)
    y = series.values
    n_obs = int(y.shape[0])
    caveats = list(series.caveats)
    use_seasonal = n_obs >= SEASONAL_PERIOD_WEEKS
    method = "seasonal_naive" if use_seasonal else "last_4_week_mean"
    if not use_seasonal:
        caveats.append(
            "Seasonal-naive baseline fell back to the last-4-week mean because "
            f"history has {n_obs} weeks (< {SEASONAL_PERIOD_WEEKS})."
        )

    if use_seasonal:
        seasonal_errors = y[SEASONAL_PERIOD_WEEKS:] - y[:-SEASONAL_PERIOD_WEEKS]
    else:
        window = min(4, n_obs)
        if n_obs > window:
            seasonal_errors = y[window:] - float(np.mean(y[-window:]))
        else:
            seasonal_errors = y - float(np.mean(y))
    if seasonal_errors.size > 1:
        sigma = float(np.std(seasonal_errors, ddof=1))
        dof = max(int(seasonal_errors.size) - 1, 1)
    else:
        sigma = (
            float(np.std(y, ddof=1))
            if n_obs > 1
            else max(abs(float(np.mean(y))) * 0.25, 1.0)
        )
        dof = max(n_obs - 1, 1)
    t_80 = float(student_t.ppf(0.90, dof))
    t_95 = float(student_t.ppf(0.975, dof))
    last_week = series.weeks[-1]
    fallback_level = float(np.mean(y[-min(4, n_obs) :]))
    points: list[ForecastPoint] = []
    for step in range(1, horizon + 1):
        if use_seasonal:
            seasonal_index = n_obs - SEASONAL_PERIOD_WEEKS + step - 1
            if 0 <= seasonal_index < n_obs:
                yhat = float(y[seasonal_index])
            else:
                yhat = fallback_level
        else:
            yhat = fallback_level
        se = sigma * float(np.sqrt(1.0 + 0.08 * (step - 1)))
        raw = _clamp_interval(
            yhat,
            yhat - t_80 * se,
            yhat + t_80 * se,
            yhat - t_95 * se,
            yhat + t_95 * se,
        )
        forecast_date = last_week + timedelta(days=7 * step)
        points.append(
            ForecastPoint(
                date=forecast_date.isoformat(),
                point=raw.point,
                lo_80=raw.lo_80,
                hi_80=raw.hi_80,
                lo_95=raw.lo_95,
                hi_95=raw.hi_95,
            )
        )
    unique_caveats = tuple(dict.fromkeys(caveats))
    return ForecastResult(
        metric=metric,
        method=method,
        horizon_weeks=horizon,
        sample_size_weeks=n_obs,
        forecasts=tuple(points),
        caveats=unique_caveats,
        history_start=series.weeks[0].isoformat(),
        history_end=series.weeks[-1].isoformat(),
    )


def _metrics_from_rolls(
    actual: list[float],
    predicted: list[float],
    lo_80: list[float],
    hi_80: list[float],
    lo_95: list[float],
    hi_95: list[float],
) -> AccuracyMetrics:
    y = np.asarray(actual, dtype=np.float64)
    yhat = np.asarray(predicted, dtype=np.float64)
    return AccuracyMetrics(
        mape=_mape(y, yhat),
        smape=_smape(y, yhat),
        mae=_mae(y, yhat),
        coverage_80=_coverage(
            y, np.asarray(lo_80, dtype=np.float64), np.asarray(hi_80, dtype=np.float64)
        ),
        coverage_95=_coverage(
            y, np.asarray(lo_95, dtype=np.float64), np.asarray(hi_95, dtype=np.float64)
        ),
        n_forecasts=int(y.size),
    )


def backtest_weekly(
    weeks: Sequence[date | str],
    values: Sequence[float],
    *,
    horizon_weeks: int = 4,
    metric: str = "job_volume",
    min_train_weeks: int | None = None,
    step: int = 1,
) -> BacktestResult:
    """Rolling-origin backtest of the seasonal model versus seasonal naive."""
    horizon = validate_horizon(horizon_weeks)
    series = align_weekly_series(weeks, values)
    y = series.values
    week_list = list(series.weeks)
    n_obs = int(y.shape[0])
    caveats = list(series.caveats)

    if n_obs < SHORT_HISTORY_WEEKS:
        caveats.append(
            f"History has {n_obs} weeks (< {SHORT_HISTORY_WEEKS}); "
            "seasonal backtesting is degraded and uses a short training window."
        )
        default_train = max(MIN_WEEKS_FOR_TREND, n_obs - horizon)
    elif n_obs < FULL_SEASONAL_HISTORY_WEEKS:
        caveats.append(
            f"History has {n_obs} weeks (< {FULL_SEASONAL_HISTORY_WEEKS}); "
            "full seasonal-naive comparison is limited because a complete extra "
            "year of holdout weeks is unavailable."
        )
        default_train = SHORT_HISTORY_WEEKS
    else:
        default_train = max(FULL_SEASONAL_HISTORY_WEEKS - horizon, SEASONAL_PERIOD_WEEKS)

    train0 = min_train_weeks if min_train_weeks is not None else default_train
    train0 = max(MIN_WEEKS_FOR_TREND, min(train0, n_obs - horizon))
    if n_obs <= horizon + MIN_WEEKS_FOR_TREND - 1 or train0 < MIN_WEEKS_FOR_TREND:
        caveats.append(
            "Not enough history to run rolling-origin backtesting; "
            "returning empty accuracy metrics."
        )
        empty = AccuracyMetrics(
            mape=None,
            smape=0.0,
            mae=0.0,
            coverage_80=0.0,
            coverage_95=0.0,
            n_forecasts=0,
        )
        return BacktestResult(
            metric=metric,
            method=METHOD_SEASONAL_TREND,
            baseline_method="seasonal_naive",
            horizon_weeks=horizon,
            n_origins=0,
            model=empty,
            baseline=empty,
            skill_score=None,
            mape_reduction_pct=None,
            smape_reduction_pct=None,
            caveats=tuple(dict.fromkeys(caveats)),
        )

    model_actual: list[float] = []
    model_pred: list[float] = []
    model_lo80: list[float] = []
    model_hi80: list[float] = []
    model_lo95: list[float] = []
    model_hi95: list[float] = []
    base_pred: list[float] = []
    base_lo80: list[float] = []
    base_hi80: list[float] = []
    base_lo95: list[float] = []
    base_hi95: list[float] = []
    origins = 0
    last_origin = n_obs - horizon
    for origin in range(train0, last_origin + 1, max(step, 1)):
        train_weeks = week_list[:origin]
        train_values = y[:origin].tolist()
        actual_slice = y[origin : origin + horizon]
        model = forecast_weekly(
            train_weeks, train_values, horizon_weeks=horizon, metric=metric
        )
        baseline = seasonal_naive_forecast(
            train_weeks, train_values, horizon_weeks=horizon, metric=metric
        )
        origins += 1
        for idx, actual in enumerate(actual_slice.tolist()):
            model_point = model.forecasts[idx]
            base_point = baseline.forecasts[idx]
            model_actual.append(float(actual))
            model_pred.append(model_point.point)
            model_lo80.append(model_point.lo_80)
            model_hi80.append(model_point.hi_80)
            model_lo95.append(model_point.lo_95)
            model_hi95.append(model_point.hi_95)
            base_pred.append(base_point.point)
            base_lo80.append(base_point.lo_80)
            base_hi80.append(base_point.hi_80)
            base_lo95.append(base_point.lo_95)
            base_hi95.append(base_point.hi_95)

    model_metrics = _metrics_from_rolls(
        model_actual, model_pred, model_lo80, model_hi80, model_lo95, model_hi95
    )
    baseline_metrics = _metrics_from_rolls(
        model_actual, base_pred, base_lo80, base_hi80, base_lo95, base_hi95
    )
    mape_reduction = _pct_reduction(baseline_metrics.mape, model_metrics.mape)
    smape_reduction = _pct_reduction(baseline_metrics.smape, model_metrics.smape)
    skill = None if mape_reduction is None else mape_reduction / 100.0
    method = forecast_weekly(
        week_list, y.tolist(), horizon_weeks=horizon, metric=metric
    ).method
    baseline_method = seasonal_naive_forecast(
        week_list, y.tolist(), horizon_weeks=horizon, metric=metric
    ).method
    return BacktestResult(
        metric=metric,
        method=method,
        baseline_method=baseline_method,
        horizon_weeks=horizon,
        n_origins=origins,
        model=model_metrics,
        baseline=baseline_metrics,
        skill_score=skill,
        mape_reduction_pct=mape_reduction,
        smape_reduction_pct=smape_reduction,
        caveats=tuple(dict.fromkeys(caveats)),
    )
