"""Importing the agent must not require live GCP credentials."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_agent_import_succeeds_without_gcp_credentials():
    env = os.environ.copy()
    env.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
    env.pop("GOOGLE_CLOUD_PROJECT", None)
    env["AG_UI_ALLOW_UNAUTHENTICATED"] = "true"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from src.agents.MasterMechanicalAgent.agent import root_agent; "
                "from src.agents.MasterMechanicalAgent.bigquery_config import "
                "bigquery_toolset, tool_config; "
                "print(root_agent.name); "
                "print(type(bigquery_toolset).__name__); "
                "print(tool_config.write_mode)"
            ),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "master_mechanical_agent" in result.stdout
    assert "LazyBigQueryToolset" in result.stdout


def test_root_agent_uses_configured_or_default_model():
    from src.agents.MasterMechanicalAgent.agent import root_agent
    from src.agents.MasterMechanicalAgent.model_config import get_agent_model
    from src.agents.MasterMechanicalAgent.subagents.hcp_records_agent import (
        hcp_records_agent,
    )

    expected = get_agent_model()
    assert root_agent.model == expected
    assert hcp_records_agent.model == expected


def test_get_agent_model_reads_env(monkeypatch):
    from src.agents.MasterMechanicalAgent.model_config import get_agent_model

    monkeypatch.delenv("AGENT_MODEL", raising=False)
    assert get_agent_model() == "gemini-3.1-flash-lite-preview"

    monkeypatch.setenv("AGENT_MODEL", "  gemini-3-flash-preview  ")
    assert get_agent_model() == "gemini-3-flash-preview"

    monkeypatch.setenv("AGENT_MODEL", "   ")
    assert get_agent_model() == "gemini-3.1-flash-lite-preview"
