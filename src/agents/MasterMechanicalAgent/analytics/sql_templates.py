"""Parameterized aggregate-only BigQuery SQL templates.

Templates return no customer or employee PII columns. Money is converted from
cents to dollars in the SELECT list. Callers must still pass rendered SQL
through ``guard_sql`` before execution.
"""

from __future__ import annotations

from datetime import date

from src.agents.MasterMechanicalAgent.bigquery_config import BIGQUERY_DATASET_REF

_JOBS = f"`{BIGQUERY_DATASET_REF}.jobs`"
_INVOICES = f"`{BIGQUERY_DATASET_REF}.job_invoices`"

WEEKLY_JOB_VOLUME_SQL = f"""
SELECT
  DATE_TRUNC(DATE(TIMESTAMP(j.created_at)), WEEK(MONDAY)) AS week_start,
  COUNT(*) AS job_count
FROM {_JOBS} AS j
WHERE DATE(TIMESTAMP(j.created_at)) >= @start_date
  AND DATE(TIMESTAMP(j.created_at)) < @end_date
GROUP BY week_start
ORDER BY week_start
LIMIT 500
""".strip()

WEEKLY_REVENUE_SQL = f"""
SELECT
  DATE_TRUNC(DATE(TIMESTAMP(j.created_at)), WEEK(MONDAY)) AS week_start,
  ROUND(SUM(j.total_amount) / 100, 2) AS revenue_dollars
FROM {_JOBS} AS j
WHERE DATE(TIMESTAMP(j.created_at)) >= @start_date
  AND DATE(TIMESTAMP(j.created_at)) < @end_date
GROUP BY week_start
ORDER BY week_start
LIMIT 500
""".strip()

WEEKLY_RECEIVABLES_SQL = f"""
SELECT
  DATE_TRUNC(DATE(TIMESTAMP(i.created_at)), WEEK(MONDAY)) AS week_start,
  COUNT(*) AS invoice_count,
  ROUND(SUM(i.total) / 100, 2) AS invoiced_dollars,
  ROUND(SUM(IF(i.status = 'paid', i.total, 0)) / 100, 2) AS collected_dollars,
  ROUND(SUM(IF(i.status = 'paid', 0, j.outstanding_balance)) / 100, 2)
    AS outstanding_dollars,
  ROUND(SUM(
    IF(
      i.status != 'paid'
      AND DATE_DIFF(@as_of_date, DATE(TIMESTAMP(i.created_at)), DAY) <= 30,
      j.outstanding_balance,
      0
    )
  ) / 100, 2) AS aging_0_30_dollars,
  ROUND(SUM(
    IF(
      i.status != 'paid'
      AND DATE_DIFF(@as_of_date, DATE(TIMESTAMP(i.created_at)), DAY) BETWEEN 31 AND 60,
      j.outstanding_balance,
      0
    )
  ) / 100, 2) AS aging_31_60_dollars,
  ROUND(SUM(
    IF(
      i.status != 'paid'
      AND DATE_DIFF(@as_of_date, DATE(TIMESTAMP(i.created_at)), DAY) BETWEEN 61 AND 90,
      j.outstanding_balance,
      0
    )
  ) / 100, 2) AS aging_61_90_dollars,
  ROUND(SUM(
    IF(
      i.status != 'paid'
      AND DATE_DIFF(@as_of_date, DATE(TIMESTAMP(i.created_at)), DAY) > 90,
      j.outstanding_balance,
      0
    )
  ) / 100, 2) AS aging_90_plus_dollars
FROM {_INVOICES} AS i
JOIN {_JOBS} AS j ON i.job_id = j.id
WHERE DATE(TIMESTAMP(i.created_at)) >= @start_date
  AND DATE(TIMESTAMP(i.created_at)) < @end_date
GROUP BY week_start
ORDER BY week_start
LIMIT 500
""".strip()

WEEKLY_JOB_VOLUME_BY_TAG_SQL = f"""
SELECT
  DATE_TRUNC(DATE(TIMESTAMP(j.created_at)), WEEK(MONDAY)) AS week_start,
  COUNT(*) AS job_count
FROM {_JOBS} AS j
WHERE DATE(TIMESTAMP(j.created_at)) >= @start_date
  AND DATE(TIMESTAMP(j.created_at)) < @end_date
  AND @cohort_tag IN UNNEST(j.tags)
GROUP BY week_start
ORDER BY week_start
LIMIT 500
""".strip()

WEEKLY_REVENUE_BY_TAG_SQL = f"""
SELECT
  DATE_TRUNC(DATE(TIMESTAMP(j.created_at)), WEEK(MONDAY)) AS week_start,
  ROUND(SUM(j.total_amount) / 100, 2) AS revenue_dollars
FROM {_JOBS} AS j
WHERE DATE(TIMESTAMP(j.created_at)) >= @start_date
  AND DATE(TIMESTAMP(j.created_at)) < @end_date
  AND @cohort_tag IN UNNEST(j.tags)
GROUP BY week_start
ORDER BY week_start
LIMIT 500
""".strip()

WEEKLY_JOB_VOLUME_BY_JOB_TYPE_SQL = f"""
SELECT
  DATE_TRUNC(DATE(TIMESTAMP(j.created_at)), WEEK(MONDAY)) AS week_start,
  COUNT(*) AS job_count
FROM {_JOBS} AS j
WHERE DATE(TIMESTAMP(j.created_at)) >= @start_date
  AND DATE(TIMESTAMP(j.created_at)) < @end_date
  AND j.job_fields.job_type = @job_type
GROUP BY week_start
ORDER BY week_start
LIMIT 500
""".strip()

WEEKLY_REVENUE_BY_JOB_TYPE_SQL = f"""
SELECT
  DATE_TRUNC(DATE(TIMESTAMP(j.created_at)), WEEK(MONDAY)) AS week_start,
  ROUND(SUM(j.total_amount) / 100, 2) AS revenue_dollars
FROM {_JOBS} AS j
WHERE DATE(TIMESTAMP(j.created_at)) >= @start_date
  AND DATE(TIMESTAMP(j.created_at)) < @end_date
  AND j.job_fields.job_type = @job_type
GROUP BY week_start
ORDER BY week_start
LIMIT 500
""".strip()

TECHNICIAN_TURNAROUND_SQL = f"""
SELECT
  ae.id AS technician_id,
  COUNT(*) AS completed_jobs,
  ROUND(AVG(TIMESTAMP_DIFF(
    TIMESTAMP(j.work_timestamps.completed_at),
    TIMESTAMP(j.work_timestamps.started_at),
    MINUTE
  )), 1) AS avg_turnaround_minutes
FROM {_JOBS} AS j
CROSS JOIN UNNEST(j.assigned_employees) AS ae
WHERE j.work_timestamps.completed_at IS NOT NULL
  AND j.work_timestamps.started_at IS NOT NULL
  AND DATE(TIMESTAMP(j.created_at)) >= @start_date
  AND DATE(TIMESTAMP(j.created_at)) < @end_date
GROUP BY technician_id
ORDER BY technician_id
LIMIT 100
""".strip()

TEMPLATE_SQL = {
    "weekly_job_volume": WEEKLY_JOB_VOLUME_SQL,
    "weekly_revenue": WEEKLY_REVENUE_SQL,
    "weekly_receivables": WEEKLY_RECEIVABLES_SQL,
    "technician_turnaround": TECHNICIAN_TURNAROUND_SQL,
    "weekly_job_volume_by_tag": WEEKLY_JOB_VOLUME_BY_TAG_SQL,
    "weekly_revenue_by_tag": WEEKLY_REVENUE_BY_TAG_SQL,
    "weekly_job_volume_by_job_type": WEEKLY_JOB_VOLUME_BY_JOB_TYPE_SQL,
    "weekly_revenue_by_job_type": WEEKLY_REVENUE_BY_JOB_TYPE_SQL,
}

PII_COLUMNS = frozenset(
    {
        "first_name",
        "last_name",
        "email",
        "mobile_number",
        "home_number",
        "work_number",
        "office_number",
        "street",
        "street_line_2",
        "notes",
        "customer",
        "customer_name",
        "phone",
    }
)


def render_template(name: str) -> str:
    """Return a named aggregate template."""
    try:
        return TEMPLATE_SQL[name]
    except KeyError as exc:
        raise KeyError(f"Unknown analytics SQL template: {name}") from exc


def template_query_params(
    start_date: date,
    end_date: date,
    as_of_date: date | None = None,
) -> dict[str, str]:
    """ISO date strings for BigQuery DATE parameters."""
    params = {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
    }
    if as_of_date is not None:
        params["as_of_date"] = as_of_date.isoformat()
    return params
