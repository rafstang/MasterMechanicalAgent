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
