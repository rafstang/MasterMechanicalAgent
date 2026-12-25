"""Tests for analytics science subagent wiring and routing."""

from __future__ import annotations

from google.adk.tools.agent_tool import AgentTool

from src.agents.MasterMechanicalAgent import root_agent
from src.agents.MasterMechanicalAgent.agent import _AGENT_INSTRUCTION
from src.agents.MasterMechanicalAgent.subagents.analytics_science_agent import (
    ANALYTICS_SCIENCE_INSTRUCTION,
    analytics_science_agent,
)


def _tool_names(agent: object) -> set[str]:
    tools = getattr(agent, "tools", []) or []
    return {getattr(tool, "name", tool.__class__.__name__) for tool in tools}


def test_root_agent_has_analytics_science_subagent_tool() -> None:
    agent_tools = [
        tool
        for tool in root_agent.tools
        if isinstance(tool, AgentTool)
        and getattr(tool, "agent", None) is analytics_science_agent
    ]
    assert len(agent_tools) == 1


def test_root_agent_does_not_expose_analytics_tools_directly() -> None:
    names = _tool_names(root_agent)
    assert "forecast_demand" not in names
    assert "estimate_change_impact" not in names
    assert "analytics_science_agent" in names


def test_root_instruction_routes_forecast_and_causal_questions() -> None:
    text = _AGENT_INSTRUCTION
    assert "analytics_science_agent" in text
    assert "Forecasts, trends, uncertainty, and causal impact" in text
    assert "did X work?" in text
    assert "how uncertain a projection is" in text


def test_analytics_subagent_has_forecast_and_causal_tools() -> None:
    names = _tool_names(analytics_science_agent)
    assert "forecast_demand" in names
    assert "estimate_change_impact" in names
    assert analytics_science_agent.name == "analytics_science_agent"


def test_analytics_subagent_enforces_deterministic_tools_and_contract() -> None:
    text = ANALYTICS_SCIENCE_INSTRUCTION
    assert "forecast_demand" in text
    assert "estimate_change_impact" in text
    assert "mental math" in text
    assert "must" in text.lower()
    assert "**Method chosen**" in text
    assert "**Point estimate + 80%/95% interval**" in text
    assert "**Sample size & backtest/diagnostic metrics**" in text
    assert "**Explicit caveats / assumptions**" in text
    assert analytics_science_agent.instruction == ANALYTICS_SCIENCE_INSTRUCTION


def test_analytics_subagent_uses_configurable_model() -> None:
    from src.agents.MasterMechanicalAgent.model_config import get_agent_model

    assert analytics_science_agent.model == get_agent_model()
