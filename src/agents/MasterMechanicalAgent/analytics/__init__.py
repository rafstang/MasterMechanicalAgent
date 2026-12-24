"""Governed analytics data layer for Master Mechanical."""

from src.agents.MasterMechanicalAgent.analytics.sql_guard import (
    ALLOWED_TABLES,
    SqlGuardConfig,
    SqlGuardError,
    guard_sql,
)

__all__ = [
    "ALLOWED_TABLES",
    "SqlGuardConfig",
    "SqlGuardError",
    "guard_sql",
]
