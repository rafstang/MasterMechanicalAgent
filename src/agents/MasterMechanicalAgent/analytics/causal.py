"""Interrupted time series and difference-in-differences estimators.

ITS uses segmented OLS with optional 52-week Fourier controls, a level shift,
and a post-period slope change. Standard errors are Newey-West HAC, with an
optional residual block bootstrap. DiD supports a collapsed 2x2 contrast and a
multi-period two-group panel; uncertainty comes from a cluster/block bootstrap.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from scipy.stats import norm
from scipy.stats import t as student_t

SEASONAL_PERIOD_WEEKS = 52
DEFAULT_HARMONICS = 2
DEFAULT_BOOTSTRAP_REPS = 399
DEFAULT_BOOTSTRAP_SEED = 42
MIN_PRE_PERIODS_FIT = 3
MIN_POST_PERIODS_FIT = 2
SMALL_PRE_PERIODS = 8
SMALL_POST_PERIODS = 4
PRETREND_ALPHA = 0.10
PLACEBO_ALPHA = 0.05

METHOD_ITS = "interrupted_time_series"
METHOD_DID_2X2 = "difference_in_differences_2x2"
METHOD_DID_PANEL = "difference_in_differences_panel"

FloatArray = NDArray[np.float64]
MethodName = Literal[
    "interrupted_time_series",
    "difference_in_differences_2x2",
    "difference_in_differences_panel",
]


class CausalError(ValueError):
    """Raised when a causal estimate cannot be produced from the given inputs."""


@dataclass(frozen=True)
class CausalDiagnostics:
    """Pre-trend, placebo, and seasonal checks attached to an estimate."""

    pre_trend_p_value: float | None = None
    pre_trend_diverged: bool | None = None
    placebo_effect: float | None = None
    placebo_p_value: float | None = None
    placebo_flagged: bool | None = None
    placebo_intervention_date: str | None = None
    seasonal_confounding_risk: bool | None = None
    seasonal_explained_share: float | None = None
    hac_lag: int | None = None
    n_bootstrap: int | None = None
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["notes"] = list(self.notes)
        return payload


@dataclass(frozen=True)
class ChartPoint:
    """One chart-ready observation with actual and counterfactual values."""

    date: str
    actual: float
    counterfactual: float
    period: str
    treated: float | None = None
    control: float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "date": self.date,
            "actual": self.actual,
            "counterfactual": self.counterfactual,
            "period": self.period,
        }
        if self.treated is not None:
            payload["treated"] = self.treated
        if self.control is not None:
            payload["control"] = self.control
        return payload


@dataclass(frozen=True)
class CausalResult:
    """Typed causal estimate with uncertainty, diagnostics, and caveats."""

    method: str
    effect_estimate: float
    relative_lift_pct: float | None
    ci_95_low: float
    ci_95_high: float
    p_value: float
    pre_periods: int
    post_periods: int
    diagnostics: CausalDiagnostics
    assumptions: tuple[str, ...]
    caveats: tuple[str, ...]
    metric: str = ""
    intervention_date: str | None = None
    intervention_end: str | None = None
    standard_error: float | None = None
    series: tuple[ChartPoint, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "effect_estimate": self.effect_estimate,
            "relative_lift_pct": self.relative_lift_pct,
            "ci_95_low": self.ci_95_low,
            "ci_95_high": self.ci_95_high,
            "p_value": self.p_value,
            "pre_periods": self.pre_periods,
            "post_periods": self.post_periods,
            "diagnostics": self.diagnostics.to_dict(),
            "assumptions": list(self.assumptions),
            "caveats": list(self.caveats),
            "metric": self.metric,
            "intervention_date": self.intervention_date,
            "intervention_end": self.intervention_end,
            "standard_error": self.standard_error,
            "series": [point.to_dict() for point in self.series],
        }


@dataclass(frozen=True)
class WeeklyPanel:
    """Aligned Monday-start weekly series used by ITS and DiD."""

    weeks: tuple[date, ...]
    values: FloatArray


def week_start(day: date) -> date:
    """Return the Monday on or before ``day``."""
    return day - timedelta(days=day.weekday())


def parse_week(value: date | str) -> date:
    if isinstance(value, date):
        return week_start(value)
    try:
        return week_start(date.fromisoformat(str(value)[:10]))
    except ValueError as exc:
        raise CausalError(f"Invalid date {value!r}; use ISO dates (YYYY-MM-DD)") from exc


def parse_iso_date(value: date | str, field: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError) as exc:
        raise CausalError(f"{field} must be an ISO date (YYYY-MM-DD)") from exc


def align_weekly_series(
    weeks: Sequence[date | str],
    values: Sequence[float],
) -> WeeklyPanel:
    """Sort, deduplicate, and fill missing weeks with zeros."""
    if len(weeks) != len(values):
        raise CausalError("weeks and values must have the same length")
    if not weeks:
        raise CausalError("at least one weekly observation is required")

    observed: dict[date, float] = {}
    for raw_week, raw_value in zip(weeks, values, strict=True):
        week = parse_week(raw_week)
        number = float(raw_value)
        if not np.isfinite(number):
            raise CausalError("weekly values must be finite numbers")
        observed[week] = number

    start = min(observed)
    end = max(observed)
    filled_weeks: list[date] = []
    filled_values: list[float] = []
    cursor = start
    while cursor <= end:
        filled_weeks.append(cursor)
        filled_values.append(observed.get(cursor, 0.0))
        cursor += timedelta(days=7)
    return WeeklyPanel(
        weeks=tuple(filled_weeks),
        values=np.asarray(filled_values, dtype=np.float64),
    )


def series_from_rows(
    rows: Sequence[Mapping[str, Any]],
    value_key: str,
    week_key: str = "week_start",
) -> WeeklyPanel:
    weeks = [parse_week(str(row[week_key])) for row in rows]
    values = [float(row[value_key]) for row in rows]
    return align_weekly_series(weeks, values)


def _n_harmonics(n_obs: int, n_other_params: int) -> int:
    budget = max(0, n_obs - n_other_params - 2)
    max_harmonics = budget // 2
    if n_obs < 16:
        return 0
    return int(min(DEFAULT_HARMONICS, max_harmonics))


def _fourier_columns(time_index: FloatArray, harmonics: int) -> list[FloatArray]:
    columns: list[FloatArray] = []
    for harmonic in range(1, harmonics + 1):
        angle = 2.0 * np.pi * harmonic * time_index / SEASONAL_PERIOD_WEEKS
        columns.append(np.sin(angle))
        columns.append(np.cos(angle))
    return columns


def newey_west_lag(n_obs: int) -> int:
    """Newey-West rule-of-thumb lag length."""
    if n_obs <= 1:
        return 0
    lag = int(np.floor(4.0 * (n_obs / 100.0) ** (2.0 / 9.0)))
    return max(1, min(lag, n_obs - 1))


def ols_hac(
    design: FloatArray,
    values: FloatArray,
    *,
    max_lag: int | None = None,
) -> tuple[FloatArray, FloatArray, FloatArray, int]:
    """OLS coefficients with Newey-West HAC covariance and standard errors."""
    n_obs, n_params = design.shape
    if n_obs <= n_params:
        raise CausalError(
            f"Need more observations ({n_obs}) than parameters ({n_params}) to fit OLS"
        )
    coef, *_ = np.linalg.lstsq(design, values, rcond=None)
    fitted = design @ coef
    residuals = values - fitted
    lag = newey_west_lag(n_obs) if max_lag is None else max(0, int(max_lag))
    gram_inv = np.linalg.pinv(design.T @ design)
    meat = np.zeros((n_params, n_params), dtype=np.float64)
    for t_idx in range(n_obs):
        xt = design[t_idx].reshape(-1, 1)
        meat += (residuals[t_idx] ** 2) * (xt @ xt.T)
    for lag_idx in range(1, lag + 1):
        weight = 1.0 - lag_idx / (lag + 1.0)
        gamma = np.zeros((n_params, n_params), dtype=np.float64)
        for t_idx in range(lag_idx, n_obs):
            xt = design[t_idx].reshape(-1, 1)
            xt_lag = design[t_idx - lag_idx].reshape(-1, 1)
            gamma += residuals[t_idx] * residuals[t_idx - lag_idx] * (xt @ xt_lag.T)
        meat += weight * (gamma + gamma.T)
    cov = gram_inv @ meat @ gram_inv
    cov *= n_obs / max(n_obs - n_params, 1)
    variances = np.maximum(np.diag(cov), 0.0)
    stderr = np.sqrt(variances)
    return coef, stderr, residuals, lag


def _two_sided_p_value(estimate: float, stderr: float, dof: int) -> float:
    if stderr <= 1e-15:
        return 1.0 if abs(estimate) <= 1e-12 else 0.0
    stat = abs(estimate) / stderr
    if dof >= 1:
        return float(2.0 * student_t.sf(stat, dof))
    return float(2.0 * norm.sf(stat))


def _relative_lift(effect: float, baseline: float) -> float | None:
    if abs(baseline) <= 1e-12:
        return None
    return float(100.0 * effect / baseline)


def _split_intervention(
    weeks: Sequence[date],
    intervention_date: date,
    intervention_end: date | None,
) -> tuple[np.ndarray, np.ndarray, tuple[date, ...]]:
    start_week = week_start(intervention_date)
    end_week = week_start(intervention_end) if intervention_end is not None else None
    if end_week is not None and end_week < start_week:
        raise CausalError("intervention_end must be on or after intervention_date")

    kept_weeks: list[date] = []
    pre_mask: list[bool] = []
    post_mask: list[bool] = []
    for week in weeks:
        if end_week is not None and week > end_week:
            continue
        kept_weeks.append(week)
        is_post = week >= start_week
        pre_mask.append(not is_post)
        post_mask.append(is_post)
    if not kept_weeks:
        raise CausalError("No weekly observations remain in the analysis window")
    pre = np.asarray(pre_mask, dtype=bool)
    post = np.asarray(post_mask, dtype=bool)
    if int(pre.sum()) < MIN_PRE_PERIODS_FIT:
        raise CausalError(
            f"Need at least {MIN_PRE_PERIODS_FIT} pre-intervention weeks; "
            f"found {int(pre.sum())}"
        )
    if int(post.sum()) < MIN_POST_PERIODS_FIT:
        raise CausalError(
            f"Need at least {MIN_POST_PERIODS_FIT} post-intervention weeks; "
            f"found {int(post.sum())}"
        )
    return pre, post, tuple(kept_weeks)


def _its_design(
    n_obs: int,
    post: FloatArray,
    *,
    harmonics: int,
    include_slope_change: bool,
) -> tuple[FloatArray, int]:
    time_index = np.arange(n_obs, dtype=np.float64)
    post_start = int(np.argmax(post > 0.5)) if np.any(post > 0.5) else n_obs
    columns: list[FloatArray] = [
        np.ones(n_obs, dtype=np.float64),
        time_index,
        post.astype(np.float64, copy=False),
    ]
    level_index = 2
    if include_slope_change:
        slope = np.zeros(n_obs, dtype=np.float64)
        slope[post > 0.5] = time_index[post > 0.5] - float(post_start)
        columns.append(slope)
    columns.extend(_fourier_columns(time_index, harmonics))
    return np.column_stack(columns), level_index


def _block_bootstrap_indices(
    n_obs: int,
    block_size: int,
    rng: np.random.Generator,
) -> NDArray[np.int64]:
    if n_obs <= 0:
        return np.asarray([], dtype=np.int64)
    size = max(1, min(block_size, n_obs))
    n_blocks = int(np.ceil(n_obs / size))
    starts = rng.integers(0, n_obs - size + 1, size=n_blocks)
    pieces = [np.arange(start, start + size) for start in starts]
    return np.concatenate(pieces)[:n_obs].astype(np.int64)


def _residual_block_bootstrap_its(
    design: FloatArray,
    values: FloatArray,
    coef: FloatArray,
    residuals: FloatArray,
    level_index: int,
    *,
    n_bootstrap: int,
    seed: int,
) -> FloatArray:
    n_obs = int(values.shape[0])
    fitted = design @ coef
    block = max(2, newey_west_lag(n_obs) + 1)
    rng = np.random.default_rng(seed)
    draws = np.empty(n_bootstrap, dtype=np.float64)
    for i in range(n_bootstrap):
        idx = _block_bootstrap_indices(n_obs, block, rng)
        y_star = fitted + residuals[idx]
        try:
            boot_coef, *_ = np.linalg.lstsq(design, y_star, rcond=None)
            draws[i] = float(boot_coef[level_index])
        except np.linalg.LinAlgError:
            draws[i] = float(coef[level_index])
    return draws


def _its_assumptions() -> tuple[str, ...]:
    return (
        "The pre-intervention trend would have continued without the change.",
        "No concurrent shock coincides with the intervention date.",
        "Seasonal Fourier controls capture recurring weekly HVAC demand patterns.",
        "The intervention date is known and is not chosen after seeing the outcome.",
    )


def _did_assumptions() -> tuple[str, ...]:
    return (
        "Treated and control cohorts would have followed parallel trends without the change.",
        "The control cohort is untreated and is not affected by spillovers.",
        "Cohort composition is stable across the pre and post windows.",
        "The intervention date is known and is not chosen after seeing the outcome.",
    )


def estimate_its(
    weeks: Sequence[date | str],
    values: Sequence[float],
    intervention_date: date | str,
    *,
    intervention_end: date | str | None = None,
    metric: str = "",
    include_seasonality: bool = True,
    include_slope_change: bool = True,
    ci_method: str = "hac",
    n_bootstrap: int = DEFAULT_BOOTSTRAP_REPS,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> CausalResult:
    """Segmented-regression ITS with Fourier seasonality and HAC or bootstrap CIs."""
    panel = align_weekly_series(weeks, values)
    start = parse_iso_date(intervention_date, "intervention_date")
    end = (
        parse_iso_date(intervention_end, "intervention_end")
        if intervention_end is not None
        else None
    )
    pre_mask, post_mask, kept_weeks = _split_intervention(panel.weeks, start, end)
    week_to_value = {
        week: float(value) for week, value in zip(panel.weeks, panel.values, strict=True)
    }
    y = np.asarray([week_to_value[week] for week in kept_weeks], dtype=np.float64)
    n_obs = int(y.shape[0])
    post = post_mask.astype(np.float64)
    n_base = 4 if include_slope_change else 3
    harmonics = _n_harmonics(n_obs, n_base) if include_seasonality else 0
    design, level_index = _its_design(
        n_obs,
        post,
        harmonics=harmonics,
        include_slope_change=include_slope_change,
    )
    coef, stderr, residuals, hac_lag = ols_hac(design, y)
    effect = float(coef[level_index])
    se = float(stderr[level_index])
    dof = max(n_obs - design.shape[1], 1)
    method_ci = ci_method.strip().lower()
    n_boot_used: int | None = None
    if method_ci in {"bootstrap", "block_bootstrap"}:
        draws = _residual_block_bootstrap_its(
            design,
            y,
            coef,
            residuals,
            level_index,
            n_bootstrap=max(int(n_bootstrap), 50),
            seed=seed,
        )
        n_boot_used = int(draws.shape[0])
        ci_low = float(np.quantile(draws, 0.025))
        ci_high = float(np.quantile(draws, 0.975))
        se = float(np.std(draws, ddof=1)) if draws.size > 1 else se
        p_value = _two_sided_p_value(effect, se, dof)
    elif method_ci in {"hac", "newey_west", "newey-west"}:
        t_crit = float(student_t.ppf(0.975, dof))
        ci_low = effect - t_crit * se
        ci_high = effect + t_crit * se
        p_value = _two_sided_p_value(effect, se, dof)
    else:
        raise CausalError("ci_method must be 'hac' or 'bootstrap'")

    counterfactual_design = design.copy()
    counterfactual_design[:, level_index] = 0.0
    if include_slope_change:
        counterfactual_design[:, level_index + 1] = 0.0
    counterfactual = counterfactual_design @ coef
    post_cf_mean = float(np.mean(counterfactual[post_mask]))
    series = tuple(
        ChartPoint(
            date=week.isoformat(),
            actual=round(float(actual), 4),
            counterfactual=round(float(cf), 4),
            period="post" if is_post else "pre",
        )
        for week, actual, cf, is_post in zip(
            kept_weeks, y, counterfactual, post_mask, strict=True
        )
    )
    caveats: list[str] = []
    if harmonics == 0 and include_seasonality:
        caveats.append(
            "Seasonal Fourier controls were omitted because the series is shorter than 16 weeks."
        )
    diagnostics = CausalDiagnostics(hac_lag=hac_lag, n_bootstrap=n_boot_used)
    lift = _relative_lift(effect, post_cf_mean)
    return CausalResult(
        method=METHOD_ITS,
        effect_estimate=round(effect, 6),
        relative_lift_pct=None if lift is None else round(lift, 4),
        ci_95_low=round(ci_low, 6),
        ci_95_high=round(ci_high, 6),
        p_value=round(float(p_value), 6),
        pre_periods=int(pre_mask.sum()),
        post_periods=int(post_mask.sum()),
        diagnostics=diagnostics,
        assumptions=_its_assumptions(),
        caveats=tuple(caveats),
        metric=metric,
        intervention_date=start.isoformat(),
        intervention_end=end.isoformat() if end is not None else None,
        standard_error=round(se, 6),
        series=series,
    )


def _align_cohorts(
    treated_weeks: Sequence[date | str],
    treated_values: Sequence[float],
    control_weeks: Sequence[date | str],
    control_values: Sequence[float],
) -> tuple[tuple[date, ...], FloatArray, FloatArray]:
    treated = align_weekly_series(treated_weeks, treated_values)
    control = align_weekly_series(control_weeks, control_values)
    start = max(treated.weeks[0], control.weeks[0])
    end = min(treated.weeks[-1], control.weeks[-1])
    if start > end:
        raise CausalError("Treated and control series do not overlap")
    treated_map = {
        week: float(value)
        for week, value in zip(treated.weeks, treated.values, strict=True)
    }
    control_map = {
        week: float(value)
        for week, value in zip(control.weeks, control.values, strict=True)
    }
    weeks: list[date] = []
    treated_y: list[float] = []
    control_y: list[float] = []
    cursor = start
    while cursor <= end:
        weeks.append(cursor)
        treated_y.append(treated_map.get(cursor, 0.0))
        control_y.append(control_map.get(cursor, 0.0))
        cursor += timedelta(days=7)
    return (
        tuple(weeks),
        np.asarray(treated_y, dtype=np.float64),
        np.asarray(control_y, dtype=np.float64),
    )


def _did_2x2_effect(
    treated: FloatArray,
    control: FloatArray,
    pre_mask: np.ndarray,
    post_mask: np.ndarray,
) -> float:
    treated_delta = float(np.mean(treated[post_mask]) - np.mean(treated[pre_mask]))
    control_delta = float(np.mean(control[post_mask]) - np.mean(control[pre_mask]))
    return treated_delta - control_delta


def _did_panel_effect(
    treated: FloatArray,
    control: FloatArray,
    post_mask: np.ndarray,
) -> tuple[float, FloatArray, FloatArray, int]:
    gap = treated - control
    n_obs = int(gap.shape[0])
    post = post_mask.astype(np.float64)
    harmonics = _n_harmonics(n_obs, 2)
    time_index = np.arange(n_obs, dtype=np.float64)
    columns: list[FloatArray] = [np.ones(n_obs, dtype=np.float64), post]
    columns.extend(_fourier_columns(time_index, harmonics))
    design = np.column_stack(columns)
    coef, stderr, _residuals, lag = ols_hac(design, gap)
    return float(coef[1]), stderr, gap, lag


def _bootstrap_did(
    treated: FloatArray,
    control: FloatArray,
    pre_mask: np.ndarray,
    post_mask: np.ndarray,
    *,
    design: str,
    n_bootstrap: int,
    seed: int,
) -> FloatArray:
    n_obs = int(treated.shape[0])
    block = max(2, newey_west_lag(n_obs) + 1)
    rng = np.random.default_rng(seed)
    draws = np.empty(n_bootstrap, dtype=np.float64)
    pre_idx = np.flatnonzero(pre_mask)
    post_idx = np.flatnonzero(post_mask)
    for i in range(n_bootstrap):
        if design == "2x2":
            pre_draw = rng.choice(pre_idx, size=pre_idx.size, replace=True)
            post_draw = rng.choice(post_idx, size=post_idx.size, replace=True)
            idx = np.concatenate([pre_draw, post_draw])
            boot_pre = np.zeros(idx.shape[0], dtype=bool)
            boot_pre[: pre_draw.size] = True
            boot_post = ~boot_pre
            draws[i] = _did_2x2_effect(
                treated[idx], control[idx], boot_pre, boot_post
            )
            continue
        sample = _block_bootstrap_indices(n_obs, block, rng)
        boot_post = post_mask[sample]
        if not np.any(boot_post) or np.all(boot_post):
            draws[i] = _did_panel_effect(treated, control, post_mask)[0]
            continue
        draws[i] = _did_panel_effect(treated[sample], control[sample], boot_post)[0]
    return draws


def estimate_did(
    treated_weeks: Sequence[date | str],
    treated_values: Sequence[float],
    control_weeks: Sequence[date | str],
    control_values: Sequence[float],
    intervention_date: date | str,
    *,
    intervention_end: date | str | None = None,
    metric: str = "",
    design: str = "panel",
    n_bootstrap: int = DEFAULT_BOOTSTRAP_REPS,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> CausalResult:
    """2x2 or multi-period DiD with cluster/block bootstrap confidence intervals."""
    start = parse_iso_date(intervention_date, "intervention_date")
    end = (
        parse_iso_date(intervention_end, "intervention_end")
        if intervention_end is not None
        else None
    )
    weeks, treated, control = _align_cohorts(
        treated_weeks, treated_values, control_weeks, control_values
    )
    pre_mask, post_mask, kept_weeks = _split_intervention(weeks, start, end)
    week_index = {week: idx for idx, week in enumerate(weeks)}
    keep_idx = np.asarray([week_index[week] for week in kept_weeks], dtype=int)
    treated_k = treated[keep_idx]
    control_k = control[keep_idx]
    design_key = design.strip().lower()
    hac_lag: int | None = None
    if design_key in {"2x2", "twobytwo", "two_by_two"}:
        method = METHOD_DID_2X2
        effect = _did_2x2_effect(treated_k, control_k, pre_mask, post_mask)
    elif design_key in {"panel", "multi", "multi_period", "multi-period"}:
        method = METHOD_DID_PANEL
        effect, _stderr, _gap, hac_lag = _did_panel_effect(
            treated_k, control_k, post_mask
        )
    else:
        raise CausalError("design must be '2x2' or 'panel'")

    draws = _bootstrap_did(
        treated_k,
        control_k,
        pre_mask,
        post_mask,
        design="2x2" if method == METHOD_DID_2X2 else "panel",
        n_bootstrap=max(int(n_bootstrap), 50),
        seed=seed,
    )
    se = float(np.std(draws, ddof=1)) if draws.size > 1 else 0.0
    ci_low = float(np.quantile(draws, 0.025))
    ci_high = float(np.quantile(draws, 0.975))
    p_value = _two_sided_p_value(effect, se, max(int(treated_k.shape[0]) - 2, 1))
    # Treated counterfactual: observed treated path minus the estimated ATT after the intervention.
    counterfactual = np.where(post_mask, treated_k - effect, treated_k)
    baseline = float(np.mean(counterfactual[post_mask]))
    series = tuple(
        ChartPoint(
            date=week.isoformat(),
            actual=round(float(t_val), 4),
            counterfactual=round(float(cf), 4),
            period="post" if is_post else "pre",
            treated=round(float(t_val), 4),
            control=round(float(c_val), 4),
        )
        for week, t_val, c_val, cf, is_post in zip(
            kept_weeks, treated_k, control_k, counterfactual, post_mask, strict=True
        )
    )
    lift = _relative_lift(effect, baseline)
    return CausalResult(
        method=method,
        effect_estimate=round(float(effect), 6),
        relative_lift_pct=None if lift is None else round(float(lift), 4),
        ci_95_low=round(ci_low, 6),
        ci_95_high=round(ci_high, 6),
        p_value=round(float(p_value), 6),
        pre_periods=int(pre_mask.sum()),
        post_periods=int(post_mask.sum()),
        diagnostics=CausalDiagnostics(
            hac_lag=hac_lag, n_bootstrap=int(draws.shape[0])
        ),
        assumptions=_did_assumptions(),
        caveats=(),
        metric=metric,
        intervention_date=start.isoformat(),
        intervention_end=end.isoformat() if end is not None else None,
        standard_error=round(se, 6),
        series=series,
    )
