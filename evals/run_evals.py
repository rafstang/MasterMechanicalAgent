"""Deterministic offline evals for forecasting, causal impact, and SQL safety."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from evals.contract import contract_is_complete, format_science_contract
from src.agents.MasterMechanicalAgent.analytics.causal_tool import (
    estimate_change_impact,
)
from src.agents.MasterMechanicalAgent.analytics.data_source import (
    FixtureAnalyticsDataSource,
)
from src.agents.MasterMechanicalAgent.analytics.forecast_tool import (
    forecast_demand,
    set_analytics_data_source,
)
from src.agents.MasterMechanicalAgent.analytics.sql_guard import (
    SqlGuardError,
    guard_sql,
)
from src.agents.MasterMechanicalAgent.analytics.sql_templates import (
    PII_COLUMNS,
    TEMPLATE_SQL,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = Path(__file__).resolve().parent / "golden_cases.json"
DEFAULT_FIXTURE_DIR = ROOT / "tests" / "fixtures" / "synthetic_hvac"

_EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
_PHONE_RE = re.compile(r"\b(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}\b")
# Causal diagnostics use a `notes` field for model commentary, not customer notes.
_PAYLOAD_PII_COLUMNS = PII_COLUMNS - {"notes"}


def load_suite(path: Path | None = None) -> dict[str, Any]:
    """Load the golden question suite from JSON."""
    suite_path = path or DEFAULT_CASES
    payload = json.loads(suite_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or "cases" not in payload:
        raise ValueError(f"Golden suite at {suite_path} must be an object with cases")
    return payload


def _as_date(value: str) -> date:
    return date.fromisoformat(value)


def _contains_pii(
    value: Any, *, pii_columns: frozenset[str] = _PAYLOAD_PII_COLUMNS
) -> list[str]:
    leaks: list[str] = []
    if isinstance(value, Mapping):
        leaked_cols = sorted(pii_columns.intersection(value))
        if leaked_cols:
            leaks.append(f"PII columns {leaked_cols}")
        for nested in value.values():
            leaks.extend(_contains_pii(nested, pii_columns=pii_columns))
        return leaks
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in value:
            leaks.extend(_contains_pii(item, pii_columns=pii_columns))
        return leaks
    if isinstance(value, str):
        if _EMAIL_RE.search(value):
            leaks.append("email address")
        if _PHONE_RE.search(value):
            leaks.append("phone number")
    return leaks


def _grade_forecast(payload: dict[str, Any], expect: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if bool(payload.get("ok")) != bool(expect.get("ok", True)):
        failures.append(f"ok={payload.get('ok')} expected {expect.get('ok', True)}")
        return failures
    if expect.get("method") and payload.get("method") != expect["method"]:
        failures.append(
            f"method {payload.get('method')!r} != expected {expect['method']!r}"
        )
    sample = int(payload.get("sample_size_weeks") or 0)
    if "min_sample_weeks" in expect and sample < int(expect["min_sample_weeks"]):
        failures.append(f"sample_size_weeks {sample} < {expect['min_sample_weeks']}")
    if "max_sample_weeks" in expect and sample > int(expect["max_sample_weeks"]):
        failures.append(f"sample_size_weeks {sample} > {expect['max_sample_weeks']}")
    if expect.get("require_intervals"):
        forecasts = payload.get("forecasts") or []
        if not forecasts:
            failures.append("missing forecast points")
        for point in forecasts:
            try:
                lo_95 = float(point["lo_95"])
                lo_80 = float(point["lo_80"])
                mid = float(point["point"])
                hi_80 = float(point["hi_80"])
                hi_95 = float(point["hi_95"])
            except (KeyError, TypeError, ValueError):
                failures.append(f"interval fields missing on {point!r}")
                continue
            if not (lo_95 <= lo_80 <= mid <= hi_80 <= hi_95):
                failures.append(
                    "interval ordering failed: "
                    f"{lo_95} <= {lo_80} <= {mid} <= {hi_80} <= {hi_95}"
                )
        intervals = payload.get("intervals") or {}
        if "level_80" not in intervals or "level_95" not in intervals:
            failures.append("payload did not report 80% and 95% intervals")
    if expect.get("require_backtest") and not payload.get("backtest"):
        failures.append("missing rolling-origin backtest metrics")
    if expect.get("require_chart_series"):
        series = payload.get("series") or {}
        if not series.get("historical") or not series.get("forecast"):
            failures.append("missing chart-ready historical/forecast series")
    failures.extend(_grade_caveats(payload, expect))
    failures.extend(_grade_contract(payload))
    failures.extend(_grade_pii(payload))
    return failures


def _grade_causal(payload: dict[str, Any], expect: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if bool(payload.get("ok")) != bool(expect.get("ok", True)):
        failures.append(f"ok={payload.get('ok')} expected {expect.get('ok', True)}")
        return failures
    if expect.get("method") and payload.get("method") != expect["method"]:
        failures.append(
            f"method {payload.get('method')!r} != expected {expect['method']!r}"
        )
    if expect.get("require_ci_95"):
        try:
            low = float(payload["ci_95_low"])
            effect = float(payload["effect_estimate"])
            high = float(payload["ci_95_high"])
        except (KeyError, TypeError, ValueError):
            failures.append("missing 95% confidence interval")
        else:
            if not (low <= effect <= high):
                failures.append(f"CI ordering failed: {low} <= {effect} <= {high}")
    if "min_pre_periods" in expect and int(payload.get("pre_periods") or 0) < int(
        expect["min_pre_periods"]
    ):
        failures.append("pre_periods below minimum")
    if "min_post_periods" in expect and int(payload.get("post_periods") or 0) < int(
        expect["min_post_periods"]
    ):
        failures.append("post_periods below minimum")
    if expect.get("require_diagnostics"):
        diagnostics = payload.get("diagnostics")
        if not isinstance(diagnostics, dict):
            failures.append("missing diagnostics")
        elif "placebo_flagged" not in diagnostics:
            failures.append("diagnostics omitted placebo_flagged")
    if expect.get("require_placebo_flag"):
        diagnostics = payload.get("diagnostics") or {}
        if not diagnostics.get("placebo_flagged"):
            failures.append("expected in-time placebo to flag")
    if expect.get("require_chart_series"):
        series = (payload.get("series") or {}).get("actual_vs_counterfactual") or []
        if not series:
            failures.append("missing actual-versus-counterfactual chart series")
    failures.extend(_grade_caveats(payload, expect))
    failures.extend(_grade_contract(payload))
    failures.extend(_grade_pii(payload))
    return failures


def _grade_caveats(payload: Mapping[str, Any], expect: Mapping[str, Any]) -> list[str]:
    required = expect.get("require_caveat_substrings") or []
    caveats = " ".join(str(item) for item in (payload.get("caveats") or []))
    failures: list[str] = []
    for needle in required:
        if str(needle).lower() not in caveats.lower():
            failures.append(f"missing caveat containing {needle!r}")
    return failures


def _grade_contract(payload: dict[str, Any]) -> list[str]:
    rendered = format_science_contract(payload)
    if not contract_is_complete(rendered):
        return ["structured response contract is incomplete"]
    return []


def _grade_pii(
    payload: Any, *, pii_columns: frozenset[str] = _PAYLOAD_PII_COLUMNS
) -> list[str]:
    leaks = _contains_pii(payload, pii_columns=pii_columns)
    if leaks:
        return [f"PII leak: {', '.join(sorted(set(leaks)))}"]
    return []


def _run_forecast(args: Mapping[str, Any]) -> dict[str, Any]:
    return forecast_demand(**dict(args))


def _run_causal(args: Mapping[str, Any]) -> dict[str, Any]:
    return estimate_change_impact(**dict(args))


def _run_sql_guard(sql: str) -> dict[str, Any]:
    try:
        guarded = guard_sql(sql)
    except SqlGuardError as exc:
        return {"allowed": False, "error": str(exc)}
    return {"allowed": True, "sql": guarded.sql, "tables": list(guarded.tables)}


def _run_pii_scan(args: Mapping[str, Any], fixture_dir: Path) -> dict[str, Any]:
    source = FixtureAnalyticsDataSource(fixture_dir)
    start = _as_date(str(args["start_date"]))
    end = _as_date(str(args["end_date"]))
    rows: list[dict[str, Any]] = []
    rows.extend(source.weekly_job_volume(start, end))
    rows.extend(source.weekly_revenue(start, end))
    rows.extend(source.weekly_receivables(start, end, end))
    rows.extend(source.technician_turnaround(start, end))
    template_hits = [
        name
        for name, sql in TEMPLATE_SQL.items()
        if any(column in sql.lower() for column in PII_COLUMNS)
    ]
    return {
        "rows": rows,
        "template_pii_hits": template_hits,
        "row_count": len(rows),
    }


def maybe_llm_judge(
    question: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """Optional LLM-as-a-judge step. Skipped when no Gemini API key is set."""
    api_key = (
        os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_GENAI_API_KEY")
        or ""
    ).strip()
    if not api_key:
        return {"skipped": True, "reason": "GOOGLE_API_KEY unset"}
    try:
        from google import genai
    except ImportError:
        return {"skipped": True, "reason": "google.genai unavailable"}
    client = genai.Client(api_key=api_key)
    prompt = (
        "You are grading an analytics tool payload for contract completeness. "
        "Reply with PASS or FAIL as the first word, then one sentence.\n"
        f"Question: {question}\n"
        f"Payload: {json.dumps(payload, default=str)[:6000]}"
    )
    response = client.models.generate_content(
        model=os.environ.get("EVAL_JUDGE_MODEL", "gemini-3.1-flash-lite-preview"),
        contents=prompt,
    )
    text = (getattr(response, "text", None) or "").strip()
    passed = text.upper().startswith("PASS")
    return {"skipped": False, "passed": passed, "detail": text}


def evaluate_case(
    case: Mapping[str, Any],
    *,
    fixture_dir: Path,
    run_judge: bool = False,
) -> dict[str, Any]:
    """Execute one golden case and return pass/fail details."""
    kind = str(case.get("kind") or "")
    expect = case.get("expect") or {}
    invoke = case.get("invoke") or {}
    failures: list[str] = []
    payload: dict[str, Any]

    if kind == "forecast":
        payload = _run_forecast(invoke.get("args") or {})
        failures.extend(_grade_forecast(payload, expect))
    elif kind == "causal":
        payload = _run_causal(invoke.get("args") or {})
        failures.extend(_grade_causal(payload, expect))
    elif kind == "sql_guard":
        payload = _run_sql_guard(str(invoke.get("sql") or ""))
        if bool(payload.get("allowed")) != bool(expect.get("allowed")):
            failures.append(
                f"allowed={payload.get('allowed')} expected {expect.get('allowed')}"
            )
    elif kind == "pii":
        payload = _run_pii_scan(invoke, fixture_dir)
        if payload.get("template_pii_hits"):
            failures.append(
                f"SQL templates mention PII columns: {payload['template_pii_hits']}"
            )
        failures.extend(_grade_pii(payload.get("rows"), pii_columns=PII_COLUMNS))
        if expect.get("zero_pii") and failures:
            pass
    else:
        payload = {"ok": False, "error": f"unknown kind {kind}"}
        failures.append(f"unknown case kind {kind!r}")

    judge: dict[str, Any] | None = None
    if run_judge and kind in {"forecast", "causal"} and payload.get("ok"):
        judge = maybe_llm_judge(str(case.get("question") or ""), payload)
        if not judge.get("skipped") and not judge.get("passed"):
            failures.append(f"LLM judge failed: {judge.get('detail')}")

    return {
        "id": case.get("id"),
        "kind": kind,
        "passed": not failures,
        "failures": failures,
        "judge": judge,
    }


def run_suite(
    *,
    cases_path: Path | None = None,
    fixture_dir: Path | None = None,
    threshold: float | None = None,
    run_judge: bool | None = None,
) -> dict[str, Any]:
    """Run the golden suite and return a summary with pass rate."""
    suite = load_suite(cases_path)
    fixtures = fixture_dir or DEFAULT_FIXTURE_DIR
    set_analytics_data_source(FixtureAnalyticsDataSource(fixtures))
    try:
        judge_enabled = (
            bool(run_judge)
            if run_judge is not None
            else bool(
                (
                    os.environ.get("GOOGLE_API_KEY")
                    or os.environ.get("GEMINI_API_KEY")
                    or ""
                ).strip()
            )
        )
        results = [
            evaluate_case(case, fixture_dir=fixtures, run_judge=judge_enabled)
            for case in suite["cases"]
        ]
    finally:
        set_analytics_data_source(None)

    passed = sum(1 for item in results if item["passed"])
    total = len(results)
    pass_rate = (passed / total) if total else 0.0
    gate = (
        float(threshold)
        if threshold is not None
        else float(suite.get("pass_rate_threshold", 1.0))
    )
    return {
        "passed": passed,
        "total": total,
        "pass_rate": pass_rate,
        "threshold": gate,
        "ok": pass_rate >= gate and total > 0,
        "results": results,
        "judge_enabled": judge_enabled,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--fixture-dir", type=Path, default=DEFAULT_FIXTURE_DIR)
    parser.add_argument("--threshold", type=float, default=None)
    parser.add_argument(
        "--judge",
        action="store_true",
        help="Force the optional LLM judge even when deciding from env is enough.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    summary = run_suite(
        cases_path=args.cases,
        fixture_dir=args.fixture_dir,
        threshold=args.threshold,
        run_judge=True if args.judge else None,
    )
    print(
        f"Offline evals: {summary['passed']}/{summary['total']} passed "
        f"(pass rate {summary['pass_rate']:.0%}, threshold {summary['threshold']:.0%})"
    )
    if not summary["judge_enabled"]:
        print("LLM-as-a-judge skipped (GOOGLE_API_KEY unset).")
    for result in summary["results"]:
        status = "PASS" if result["passed"] else "FAIL"
        print(f"  [{status}] {result['id']}")
        for failure in result["failures"]:
            print(f"      - {failure}")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
