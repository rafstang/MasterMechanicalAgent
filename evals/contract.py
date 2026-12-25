"""Structured analytics response contract used by the offline eval harness."""

from __future__ import annotations

from typing import Any

CONTRACT_HEADINGS = (
    "Method chosen",
    "Point estimate + 80%/95% interval",
    "Sample size & backtest/diagnostic metrics",
    "Explicit caveats / assumptions",
)


def format_science_contract(payload: dict[str, Any]) -> str:
    """Render a tool payload into the four-section science contract."""
    method = payload.get("method") or "unknown"
    caveats = payload.get("caveats") or []
    assumptions = payload.get("assumptions") or []
    caveat_lines = [str(item) for item in [*caveats, *assumptions]] or [
        "None reported by the tool."
    ]

    if "forecasts" in payload:
        first = (payload.get("forecasts") or [{}])[0]
        interval = (
            f"point {first.get('point')}; "
            f"80% [{first.get('lo_80')}, {first.get('hi_80')}]; "
            f"95% [{first.get('lo_95')}, {first.get('hi_95')}]"
        )
        sample = (
            f"sample_size_weeks={payload.get('sample_size_weeks')}; "
            f"backtest={payload.get('backtest')}"
        )
    else:
        interval = (
            f"effect {payload.get('effect_estimate')}; "
            f"95% CI [{payload.get('ci_95_low')}, {payload.get('ci_95_high')}]"
        )
        sample = (
            f"pre_periods={payload.get('pre_periods')}; "
            f"post_periods={payload.get('post_periods')}; "
            f"p_value={payload.get('p_value')}; "
            f"diagnostics={payload.get('diagnostics')}"
        )

    sections = [
        f"**Method chosen**\n{method}",
        f"**Point estimate + 80%/95% interval**\n{interval}",
        f"**Sample size & backtest/diagnostic metrics**\n{sample}",
        "**Explicit caveats / assumptions**\n" + "\n".join(caveat_lines),
    ]
    return "\n\n".join(sections)


def contract_is_complete(text: str) -> bool:
    """Return True when every required contract heading is present."""
    return all(heading in text for heading in CONTRACT_HEADINGS)
