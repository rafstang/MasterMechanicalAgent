"""Shared BigQuery toolset configuration for Master Mechanical agents."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import google.auth
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.integrations.bigquery.bigquery_credentials import (
    BigQueryCredentialsConfig,
)
from google.adk.integrations.bigquery.bigquery_toolset import BigQueryToolset
from google.adk.integrations.bigquery.config import BigQueryToolConfig, WriteMode
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.base_toolset import BaseToolset

if TYPE_CHECKING:
    from google.auth.credentials import Credentials

BIGQUERY_PROJECT_ID = (
    os.environ.get("GOOGLE_CLOUD_PROJECT") or "mastermechanical"
).strip()
BIGQUERY_DATASET_ID = "dev_Master_Mechanical"
BIGQUERY_DATASET_REF = f"{BIGQUERY_PROJECT_ID}.{BIGQUERY_DATASET_ID}"

_DEFAULT_TOOL_FILTER = [
    "list_dataset_ids",
    "get_dataset_info",
    "list_table_ids",
    "get_table_info",
    "execute_sql",
]

_LOOKUP_TOOL_FILTER = [
    "get_table_info",
    "execute_sql",
]

tool_config = BigQueryToolConfig(
    write_mode=WriteMode.BLOCKED,
    compute_project_id=BIGQUERY_PROJECT_ID,
    application_name="mastermechanical-agent",
)

_credentials_config_cache: BigQueryCredentialsConfig | None = None


def _load_credentials() -> Credentials:
    """Load service-account or ADC credentials. Called on first BigQuery use."""
    creds_file = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if creds_file and os.path.exists(creds_file):
        creds, _ = google.auth.load_credentials_from_file(creds_file)
        return creds
    application_default_credentials, _ = google.auth.default()
    return application_default_credentials


def get_bigquery_credentials() -> Credentials:
    """Public lazy accessor used by analytics data sources."""
    return _load_credentials()


def _credentials_config() -> BigQueryCredentialsConfig:
    """Return a cached credentials config, loading credentials on first use."""
    global _credentials_config_cache
    if _credentials_config_cache is None:
        _credentials_config_cache = BigQueryCredentialsConfig(
            credentials=_load_credentials()
        )
    return _credentials_config_cache


def make_bigquery_toolset(
    *,
    tool_filter: list[str] | None = None,
) -> BigQueryToolset:
    """Build a BigQuery toolset, loading credentials immediately."""
    return BigQueryToolset(
        credentials_config=_credentials_config(),
        bigquery_tool_config=tool_config,
        tool_filter=tool_filter or _DEFAULT_TOOL_FILTER,
    )


class LazyBigQueryToolset(BaseToolset):
    """BigQuery toolset that loads credentials on first tool listing, not import."""

    def __init__(self, *, tool_filter: list[str] | None = None) -> None:
        selected = tool_filter or _DEFAULT_TOOL_FILTER
        super().__init__(tool_filter=selected)
        self._selected_filter = selected
        self._inner: BigQueryToolset | None = None

    def _ensure_inner(self) -> BigQueryToolset:
        if self._inner is None:
            self._inner = make_bigquery_toolset(tool_filter=self._selected_filter)
        return self._inner

    async def get_tools(
        self,
        readonly_context: ReadonlyContext | None = None,
    ) -> list[BaseTool]:
        return await self._ensure_inner().get_tools(readonly_context)

    async def close(self) -> None:
        if self._inner is not None:
            await self._inner.close()


bigquery_toolset = LazyBigQueryToolset()
hcp_lookup_bigquery_toolset = LazyBigQueryToolset(tool_filter=_LOOKUP_TOOL_FILTER)
