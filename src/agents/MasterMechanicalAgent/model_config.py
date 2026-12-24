"""Configurable Gemini model id for Master Mechanical agents."""

from __future__ import annotations

import os

DEFAULT_AGENT_MODEL = "gemini-3.1-flash-lite-preview"


def get_agent_model() -> str:
    """Return AGENT_MODEL when set, otherwise the flash-lite default."""
    configured = (os.environ.get("AGENT_MODEL") or "").strip()
    return configured or DEFAULT_AGENT_MODEL
