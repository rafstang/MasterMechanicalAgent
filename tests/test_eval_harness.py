"""Unit tests for the offline analytics eval harness."""

from __future__ import annotations

from pathlib import Path

from evals.contract import (
    CONTRACT_HEADINGS,
    contract_is_complete,
    format_science_contract,
)
from evals.run_evals import (
    _grade_forecast,
    evaluate_case,
    load_suite,
    maybe_llm_judge,
    run_suite,
)

CASES = Path(__file__).resolve().parents[1] / "evals" / "golden_cases.json"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_hvac"


def test_golden_suite_covers_required_kinds() -> None:
    suite = load_suite(CASES)
    kinds = {case["kind"] for case in suite["cases"]}
    ids = {case["id"] for case in suite["cases"]}
    assert suite["pass_rate_threshold"] == 1.0
    assert {"forecast", "causal", "sql_guard", "pii"} <= kinds
    assert "forecast_short_history" in ids
    assert "causal_its_promo" in ids
    assert "causal_did_job_types" in ids
    assert "causal_placebo_caveat" in ids
    assert "pii_fixture_aggregates" in ids


def test_forecast_grader_rejects_inverted_intervals() -> None:
    payload = {
        "ok": True,
        "method": "seasonal_fourier_trend",
        "sample_size_weeks": 120,
        "forecasts": [
            {
                "date": "2026-12-21",
                "point": 10.0,
                "lo_80": 12.0,
                "hi_80": 9.0,
                "lo_95": 8.0,
                "hi_95": 13.0,
            }
        ],
        "intervals": {"level_80": [{}], "level_95": [{}]},
        "backtest": {"model": {"mape": 0.1}},
        "series": {"historical": [{}], "forecast": [{}]},
        "caveats": [],
    }
    failures = _grade_forecast(
        payload,
        {
            "ok": True,
            "method": "seasonal_fourier_trend",
            "require_intervals": True,
            "require_backtest": True,
            "require_chart_series": True,
        },
    )
    assert any("interval ordering failed" in item for item in failures)


def test_contract_renderer_emits_required_headings() -> None:
    text = format_science_contract(
        {
            "method": "seasonal_fourier_trend",
            "sample_size_weeks": 100,
            "forecasts": [
                {
                    "point": 1,
                    "lo_80": 0,
                    "hi_80": 2,
                    "lo_95": 0,
                    "hi_95": 3,
                }
            ],
            "backtest": {"model": {"mape": 0.1}},
            "caveats": ["Short history"],
        }
    )
    assert contract_is_complete(text)
    for heading in CONTRACT_HEADINGS:
        assert heading in text


def test_llm_judge_skips_without_api_key(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_GENAI_API_KEY", raising=False)
    result = maybe_llm_judge("forecast jobs", {"ok": True})
    assert result["skipped"] is True
    assert "GOOGLE_API_KEY" in result["reason"]


def test_offline_suite_meets_pass_rate_threshold(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_GENAI_API_KEY", raising=False)
    summary = run_suite(cases_path=CASES, fixture_dir=FIXTURE_DIR, run_judge=False)
    failed = [item for item in summary["results"] if not item["passed"]]
    assert failed == [], failed
    assert summary["ok"] is True
    assert summary["pass_rate"] >= summary["threshold"]
    assert summary["judge_enabled"] is False


def test_sql_guard_case_rejects_delete() -> None:
    result = evaluate_case(
        {
            "id": "delete",
            "kind": "sql_guard",
            "invoke": {"sql": "DELETE FROM jobs"},
            "expect": {"allowed": False},
        },
        fixture_dir=FIXTURE_DIR,
    )
    assert result["passed"] is True
