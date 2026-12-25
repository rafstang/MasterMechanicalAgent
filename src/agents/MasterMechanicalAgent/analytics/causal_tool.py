"""ADK tool that estimates the impact of an operational change."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from google.adk.tools.function_tool import FunctionTool

from src.agents.MasterMechanicalAgent.analytics.causal import (
    CausalError,
    estimate_did,
    estimate_its,
    series_from_rows,
)
from src.agents.MasterMechanicalAgent.analytics.data_source import (
    AnalyticsDataSource,
    validate_cohort_filters,
)
from src.agents.MasterMechanicalAgent.analytics.forecast_tool import (
    get_analytics_data_source,
    resolve_metric,
)
from src.agents.MasterMechanicalAgent.analytics.forecasting import ForecastError

_DEFAULT_LOOKBACK_DAYS = 7 * 80
_DEFAULT_POST_DAYS = 7 * 16

_METRIC_VALUE_KEYS = {
    "job_volume": "job_count",
    "revenue_usd": "revenue_dollars",
    "receivables_collected_usd": "collected_dollars",
}


def _parse_optional_date(value: str | date | None, field: str) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise CausalError(f"{field} must be an ISO date (YYYY-MM-DD)") from exc


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _load_metric_rows(
    source: AnalyticsDataSource,
    metric: str,
    start_date: date,
    end_date: date,
    *,
    tag: str | None = None,
    job_type: str | None = None,
) -> list[dict[str, Any]]:
    if tag or job_type:
        if metric == "receivables_collected_usd":
            raise CausalError(
                "Cohort comparisons currently support job_volume and revenue_usd only"
            )
        loader = (
            source.weekly_job_volume_by_cohort
            if metric == "job_volume"
            else source.weekly_revenue_by_cohort
        )
        return list(loader(start_date, end_date, tag=tag, job_type=job_type))
    if metric == "job_volume":
        return list(source.weekly_job_volume(start_date, end_date))
    if metric == "revenue_usd":
        return list(source.weekly_revenue(start_date, end_date))
    as_of = end_date - timedelta(days=1)
    return list(source.weekly_receivables(start_date, end_date, as_of))


def _choose_method(
    method: str,
    *,
    has_cohorts: bool,
) -> str:
    key = (method or "auto").strip().lower()
    if key in {"", "auto"}:
        return "did" if has_cohorts else "its"
    if key in {"its", "interrupted_time_series", "interrupted-time-series"}:
        return "its"
    if key in {"did", "difference_in_differences", "difference-in-differences"}:
        return "did"
    if key in {"did_2x2", "2x2"}:
        return "did_2x2"
    if key in {"did_panel", "panel"}:
        return "did_panel"
    raise CausalError(
        "method must be 'auto', 'its', 'did', 'did_2x2', or 'did_panel'"
    )


def _summary(payload: dict[str, Any]) -> str:
    effect = payload["effect_estimate"]
    lift = payload["relative_lift_pct"]
    lift_txt = "" if lift is None else f" ({lift:.1f}% relative lift)"
    text = (
        f"{payload['metric']} {payload['method']} effect {effect:.3f}{lift_txt}; "
        f"95% CI [{payload['ci_95_low']:.3f}, {payload['ci_95_high']:.3f}], "
        f"p={payload['p_value']:.3f} over {payload['pre_periods']} pre and "
        f"{payload['post_periods']} post periods."
    )
    caveats = payload.get("caveats") or []
    if caveats:
        text += " Caveats: " + " ".join(caveats)
    return text


def estimate_change_impact(
    metric: str,
    intervention_date: str,
    method: str = "auto",
    intervention_end: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    tag: str | None = None,
    job_type: str | None = None,
    treated_tag: str | None = None,
    control_tag: str | None = None,
    treated_job_type: str | None = None,
    control_job_type: str | None = None,
    did_design: str = "panel",
) -> dict[str, Any]:
    """Estimate whether a promo, pricing change, or dispatch shift moved a metric.

    Auto-selects difference-in-differences when treated and control cohorts or
    tags are provided, and interrupted time series for a single before/after
    series. Returns effect size, 95% CI, p-value, diagnostics, assumptions,
    caveats, and a chart-ready actual-versus-counterfactual series.
    """
    try:
        try:
            canonical = resolve_metric(metric)
        except ForecastError as exc:
            raise CausalError(str(exc)) from exc
        start_intervention = _parse_optional_date(intervention_date, "intervention_date")
        if start_intervention is None:
            raise CausalError("intervention_date is required (YYYY-MM-DD)")
        end_intervention = _parse_optional_date(intervention_end, "intervention_end")
        parsed_end = _parse_optional_date(end_date, "end_date") or (
            (end_intervention or start_intervention) + timedelta(days=_DEFAULT_POST_DAYS)
        )
        parsed_start = _parse_optional_date(start_date, "start_date") or (
            start_intervention - timedelta(days=_DEFAULT_LOOKBACK_DAYS)
        )
        if parsed_start >= parsed_end:
            raise CausalError("start_date must be before end_date")
        if start_intervention < parsed_start or start_intervention >= parsed_end:
            raise CausalError(
                "intervention_date must fall inside the analysis window "
                f"{parsed_start.isoformat()} to {parsed_end.isoformat()}"
            )

        treated_tag = _blank_to_none(treated_tag)
        control_tag = _blank_to_none(control_tag)
        treated_job_type = _blank_to_none(treated_job_type)
        control_job_type = _blank_to_none(control_job_type)
        tag = _blank_to_none(tag)
        job_type = _blank_to_none(job_type)
        has_tag_cohorts = treated_tag is not None or control_tag is not None
        has_type_cohorts = treated_job_type is not None or control_job_type is not None
        if has_tag_cohorts and has_type_cohorts:
            raise CausalError("Specify treated/control tags or job types, not both")
        if has_tag_cohorts and (treated_tag is None or control_tag is None):
            raise CausalError("DiD tag comparisons require both treated_tag and control_tag")
        if has_type_cohorts and (
            treated_job_type is None or control_job_type is None
        ):
            raise CausalError(
                "DiD job-type comparisons require both treated_job_type and control_job_type"
            )
        has_cohorts = has_tag_cohorts or has_type_cohorts
        chosen = _choose_method(method, has_cohorts=has_cohorts)
        if chosen != "its" and not has_cohorts:
            raise CausalError(
                "DiD requires treated_tag/control_tag or treated_job_type/control_job_type"
            )
        if chosen == "its" and has_cohorts:
            raise CausalError("ITS does not take treated/control cohorts; use method='did'")

        source = get_analytics_data_source()
        value_key = _METRIC_VALUE_KEYS[canonical]
        if chosen == "its":
            if tag or job_type:
                validate_cohort_filters(tag, job_type)
            rows = _load_metric_rows(
                source,
                canonical,
                parsed_start,
                parsed_end,
                tag=tag,
                job_type=job_type,
            )
            if not rows:
                raise CausalError(
                    f"No weekly history found for {canonical} between "
                    f"{parsed_start.isoformat()} and {parsed_end.isoformat()}."
                )
            series = series_from_rows(rows, value_key)
            result = estimate_its(
                series.weeks,
                series.values.tolist(),
                start_intervention,
                intervention_end=end_intervention,
                metric=canonical,
            )
        else:
            if has_tag_cohorts:
                validate_cohort_filters(treated_tag, None)
                validate_cohort_filters(control_tag, None)
                treated_rows = _load_metric_rows(
                    source,
                    canonical,
                    parsed_start,
                    parsed_end,
                    tag=treated_tag,
                )
                control_rows = _load_metric_rows(
                    source,
                    canonical,
                    parsed_start,
                    parsed_end,
                    tag=control_tag,
                )
            else:
                validate_cohort_filters(None, treated_job_type)
                validate_cohort_filters(None, control_job_type)
                treated_rows = _load_metric_rows(
                    source,
                    canonical,
                    parsed_start,
                    parsed_end,
                    job_type=treated_job_type,
                )
                control_rows = _load_metric_rows(
                    source,
                    canonical,
                    parsed_start,
                    parsed_end,
                    job_type=control_job_type,
                )
            if not treated_rows or not control_rows:
                raise CausalError(
                    "Treated and control cohorts both need weekly history in the analysis window."
                )
            treated_series = series_from_rows(treated_rows, value_key)
            control_series = series_from_rows(control_rows, value_key)
            design = "2x2" if chosen == "did_2x2" else did_design
            if chosen == "did_panel":
                design = "panel"
            result = estimate_did(
                treated_series.weeks,
                treated_series.values.tolist(),
                control_series.weeks,
                control_series.values.tolist(),
                start_intervention,
                intervention_end=end_intervention,
                metric=canonical,
                design=design,
            )

        payload = result.to_dict()
        payload.update(
            {
                "ok": True,
                "metric": canonical,
                "history_start": parsed_start.isoformat(),
                "history_end": parsed_end.isoformat(),
                "treated_tag": treated_tag,
                "control_tag": control_tag,
                "treated_job_type": treated_job_type,
                "control_job_type": control_job_type,
                "series": {
                    "actual_vs_counterfactual": payload["series"],
                },
            }
        )
        payload["summary"] = _summary(payload)
        return payload
    except (CausalError, ValueError, TypeError) as exc:
        return {
            "ok": False,
            "error": str(exc),
            "metric": metric,
            "intervention_date": intervention_date,
            "method": method,
            "caveats": [str(exc)],
        }


ESTIMATE_CHANGE_IMPACT_TOOL = FunctionTool(estimate_change_impact)
