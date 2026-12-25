"""Unified analytics data source backed by BigQuery or synthetic fixtures."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from src.agents.MasterMechanicalAgent.analytics.sql_guard import (
    SqlGuardConfig,
    guard_sql,
)
from src.agents.MasterMechanicalAgent.analytics.sql_templates import (
    PII_COLUMNS,
    render_template,
    template_query_params,
)
from src.agents.MasterMechanicalAgent.bigquery_config import (
    BIGQUERY_PROJECT_ID,
    get_bigquery_credentials,
)

DEFAULT_FIXTURE_DIR = (
    Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "synthetic_hvac"
)

WEEKLY_JOB_VOLUME_COLUMNS = ("week_start", "job_count")
WEEKLY_REVENUE_COLUMNS = ("week_start", "revenue_dollars")
WEEKLY_RECEIVABLES_COLUMNS = (
    "week_start",
    "invoice_count",
    "invoiced_dollars",
    "collected_dollars",
    "outstanding_dollars",
    "aging_0_30_dollars",
    "aging_31_60_dollars",
    "aging_61_90_dollars",
    "aging_90_plus_dollars",
)
TECHNICIAN_TURNAROUND_COLUMNS = (
    "technician_id",
    "completed_jobs",
    "avg_turnaround_minutes",
)
_COHORT_TOKEN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
ALLOWED_JOB_TYPES = frozenset(
    {"cooling_repair", "cooling_maintenance", "heating", "install"}
)


class AnalyticsDataSource(Protocol):
    """Aggregate analytics queries shared by live BigQuery and fixtures."""

    def weekly_job_volume(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]: ...

    def weekly_revenue(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]: ...

    def weekly_receivables(
        self,
        start_date: date,
        end_date: date,
        as_of_date: date | None = None,
    ) -> list[dict[str, Any]]: ...

    def technician_turnaround(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]: ...

    def weekly_job_volume_by_cohort(
        self,
        start_date: date,
        end_date: date,
        *,
        tag: str | None = None,
        job_type: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def weekly_revenue_by_cohort(
        self,
        start_date: date,
        end_date: date,
        *,
        tag: str | None = None,
        job_type: str | None = None,
    ) -> list[dict[str, Any]]: ...


def _parse_date(value: str) -> date:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date()


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _dollars(cents: float) -> float:
    return round(float(cents) / 100.0, 2)


def _assert_no_pii(rows: Sequence[Mapping[str, Any]]) -> None:
    for row in rows:
        leaked = PII_COLUMNS.intersection(row)
        if leaked:
            raise ValueError(f"Aggregate result leaked PII columns: {sorted(leaked)}")


def validate_cohort_filters(
    tag: str | None = None, job_type: str | None = None
) -> tuple[str | None, str | None]:
    """Allow only simple tag / job-type tokens before they reach SQL or fixtures."""
    clean_tag = None if tag is None or str(tag).strip() == "" else str(tag).strip().lower()
    clean_type = (
        None
        if job_type is None or str(job_type).strip() == ""
        else str(job_type).strip().lower()
    )
    if clean_tag is not None and not _COHORT_TOKEN.fullmatch(clean_tag):
        raise ValueError(
            "tag must be a short lowercase token of letters, digits, '_' or '-'"
        )
    if clean_type is not None and clean_type not in ALLOWED_JOB_TYPES:
        allowed = ", ".join(sorted(ALLOWED_JOB_TYPES))
        raise ValueError(f"job_type must be one of: {allowed}")
    if clean_tag is None and clean_type is None:
        raise ValueError("cohort queries require a tag or job_type")
    if clean_tag is not None and clean_type is not None:
        raise ValueError("pass either tag or job_type, not both")
    return clean_tag, clean_type


def _job_in_cohort(
    job: Mapping[str, Any], tag: str | None, job_type: str | None
) -> bool:
    if tag is not None:
        tags = [str(item).strip().lower() for item in (job.get("tags") or [])]
        return tag in tags
    fields = job.get("job_fields") or {}
    return str(fields.get("job_type") or "").strip().lower() == job_type


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, datetime):
            out[key] = value.date().isoformat()
        elif isinstance(value, date):
            out[key] = value.isoformat()
        else:
            out[key] = value
    return out


class FixtureAnalyticsDataSource:
    """Deterministic aggregates computed from synthetic HVAC fixtures."""

    def __init__(self, fixture_dir: Path | None = None) -> None:
        self.fixture_dir = Path(fixture_dir) if fixture_dir else DEFAULT_FIXTURE_DIR
        self._jobs = self._load("jobs.json")
        self._invoices = self._load("job_invoices.json")
        self._jobs_by_id = {job["id"]: job for job in self._jobs}

    def _load(self, name: str) -> list[dict[str, Any]]:
        path = self.fixture_dir / name
        payload = json.loads(path.read_text())
        if not isinstance(payload, list):
            raise ValueError(f"Fixture {name} must be a JSON array")
        return payload

    def weekly_job_volume(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        counts: dict[date, int] = defaultdict(int)
        for job in self._jobs:
            created = _parse_date(str(job["created_at"]))
            if start_date <= created < end_date:
                counts[_week_start(created)] += 1
        rows = [
            {"week_start": week.isoformat(), "job_count": counts[week]}
            for week in sorted(counts)
        ]
        _assert_no_pii(rows)
        return rows

    def weekly_revenue(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        totals: dict[date, float] = defaultdict(float)
        for job in self._jobs:
            created = _parse_date(str(job["created_at"]))
            if start_date <= created < end_date:
                totals[_week_start(created)] += float(job["total_amount"])
        rows = [
            {"week_start": week.isoformat(), "revenue_dollars": _dollars(totals[week])}
            for week in sorted(totals)
        ]
        _assert_no_pii(rows)
        return rows

    def weekly_receivables(
        self,
        start_date: date,
        end_date: date,
        as_of_date: date | None = None,
    ) -> list[dict[str, Any]]:
        as_of = as_of_date or (end_date - timedelta(days=1))
        buckets: dict[date, dict[str, float]] = {}
        for invoice in self._invoices:
            created = _parse_date(str(invoice["created_at"]))
            if not (start_date <= created < end_date):
                continue
            week = _week_start(created)
            slot = buckets.setdefault(
                week,
                {
                    "invoice_count": 0,
                    "invoiced_cents": 0.0,
                    "collected_cents": 0.0,
                    "outstanding_cents": 0.0,
                    "aging_0_30_cents": 0.0,
                    "aging_31_60_cents": 0.0,
                    "aging_61_90_cents": 0.0,
                    "aging_90_plus_cents": 0.0,
                },
            )
            total = float(invoice["total"])
            slot["invoice_count"] += 1
            slot["invoiced_cents"] += total
            job = self._jobs_by_id[str(invoice["job_id"])]
            outstanding = float(job["outstanding_balance"])
            if invoice["status"] == "paid":
                slot["collected_cents"] += total
                continue
            slot["outstanding_cents"] += outstanding
            age = (as_of - created).days
            if age <= 30:
                slot["aging_0_30_cents"] += outstanding
            elif age <= 60:
                slot["aging_31_60_cents"] += outstanding
            elif age <= 90:
                slot["aging_61_90_cents"] += outstanding
            else:
                slot["aging_90_plus_cents"] += outstanding

        rows: list[dict[str, Any]] = []
        for week in sorted(buckets):
            slot = buckets[week]
            rows.append(
                {
                    "week_start": week.isoformat(),
                    "invoice_count": int(slot["invoice_count"]),
                    "invoiced_dollars": _dollars(slot["invoiced_cents"]),
                    "collected_dollars": _dollars(slot["collected_cents"]),
                    "outstanding_dollars": _dollars(slot["outstanding_cents"]),
                    "aging_0_30_dollars": _dollars(slot["aging_0_30_cents"]),
                    "aging_31_60_dollars": _dollars(slot["aging_31_60_cents"]),
                    "aging_61_90_dollars": _dollars(slot["aging_61_90_cents"]),
                    "aging_90_plus_dollars": _dollars(slot["aging_90_plus_cents"]),
                }
            )
        _assert_no_pii(rows)
        return rows

    def technician_turnaround(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        totals: dict[str, list[float]] = defaultdict(list)
        for job in self._jobs:
            created = _parse_date(str(job["created_at"]))
            if not (start_date <= created < end_date):
                continue
            stamps = job.get("work_timestamps") or {}
            started = stamps.get("started_at")
            completed = stamps.get("completed_at")
            if not started or not completed:
                continue
            start_dt = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(str(completed).replace("Z", "+00:00"))
            minutes = (end_dt - start_dt).total_seconds() / 60.0
            for assigned in job.get("assigned_employees") or []:
                tech_id = str(assigned["id"])
                totals[tech_id].append(minutes)
        rows = [
            {
                "technician_id": tech_id,
                "completed_jobs": len(values),
                "avg_turnaround_minutes": round(sum(values) / len(values), 1),
            }
            for tech_id, values in sorted(totals.items())
        ]
        _assert_no_pii(rows)
        return rows

    def weekly_job_volume_by_cohort(
        self,
        start_date: date,
        end_date: date,
        *,
        tag: str | None = None,
        job_type: str | None = None,
    ) -> list[dict[str, Any]]:
        clean_tag, clean_type = validate_cohort_filters(tag, job_type)
        counts: dict[date, int] = defaultdict(int)
        for job in self._jobs:
            created = _parse_date(str(job["created_at"]))
            if start_date <= created < end_date and _job_in_cohort(
                job, clean_tag, clean_type
            ):
                counts[_week_start(created)] += 1
        rows = [
            {"week_start": week.isoformat(), "job_count": counts[week]}
            for week in sorted(counts)
        ]
        _assert_no_pii(rows)
        return rows

    def weekly_revenue_by_cohort(
        self,
        start_date: date,
        end_date: date,
        *,
        tag: str | None = None,
        job_type: str | None = None,
    ) -> list[dict[str, Any]]:
        clean_tag, clean_type = validate_cohort_filters(tag, job_type)
        totals: dict[date, float] = defaultdict(float)
        for job in self._jobs:
            created = _parse_date(str(job["created_at"]))
            if start_date <= created < end_date and _job_in_cohort(
                job, clean_tag, clean_type
            ):
                totals[_week_start(created)] += float(job["total_amount"])
        rows = [
            {"week_start": week.isoformat(), "revenue_dollars": _dollars(totals[week])}
            for week in sorted(totals)
        ]
        _assert_no_pii(rows)
        return rows


class BigQueryAnalyticsDataSource:
    """Live BigQuery aggregates with SQL guard and bytes-billed enforcement."""

    def __init__(
        self,
        *,
        client: Any | None = None,
        guard_config: SqlGuardConfig | None = None,
        maximum_bytes_billed: int | None = None,
    ) -> None:
        self._client = client
        self.guard_config = guard_config or SqlGuardConfig()
        if maximum_bytes_billed is not None:
            self.guard_config = SqlGuardConfig(
                allowed_tables=self.guard_config.allowed_tables,
                default_limit=self.guard_config.default_limit,
                max_limit=self.guard_config.max_limit,
                maximum_bytes_billed=maximum_bytes_billed,
                project_id=self.guard_config.project_id,
                dataset_id=self.guard_config.dataset_id,
            )

    def _get_client(self) -> Any:
        if self._client is None:
            from google.cloud import bigquery

            self._client = bigquery.Client(
                project=BIGQUERY_PROJECT_ID,
                credentials=get_bigquery_credentials(),
            )
        return self._client

    def execute(
        self,
        sql: str,
        params: Mapping[str, str] | None = None,
        param_types: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        guarded = guard_sql(sql, self.guard_config)
        job_config = self._job_config(
            guarded.maximum_bytes_billed, params or {}, param_types or {}
        )
        result = self._get_client().query(guarded.sql, job_config=job_config).result()
        rows = [_normalize_row(dict(row)) for row in result]
        _assert_no_pii(rows)
        return rows

    def _job_config(
        self,
        maximum_bytes_billed: int,
        params: Mapping[str, str],
        param_types: Mapping[str, str] | None = None,
    ) -> Any:
        from google.cloud import bigquery

        types = param_types or {}
        query_parameters = [
            bigquery.ScalarQueryParameter(name, types.get(name, "DATE"), value)
            for name, value in params.items()
        ]
        return bigquery.QueryJobConfig(
            maximum_bytes_billed=maximum_bytes_billed,
            query_parameters=query_parameters,
        )

    def weekly_job_volume(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        return self.execute(
            render_template("weekly_job_volume"),
            template_query_params(start_date, end_date),
        )

    def weekly_revenue(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        return self.execute(
            render_template("weekly_revenue"),
            template_query_params(start_date, end_date),
        )

    def weekly_receivables(
        self,
        start_date: date,
        end_date: date,
        as_of_date: date | None = None,
    ) -> list[dict[str, Any]]:
        as_of = as_of_date or (end_date - timedelta(days=1))
        return self.execute(
            render_template("weekly_receivables"),
            template_query_params(start_date, end_date, as_of),
        )

    def technician_turnaround(
        self, start_date: date, end_date: date
    ) -> list[dict[str, Any]]:
        return self.execute(
            render_template("technician_turnaround"),
            template_query_params(start_date, end_date),
        )

    def weekly_job_volume_by_cohort(
        self,
        start_date: date,
        end_date: date,
        *,
        tag: str | None = None,
        job_type: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._cohort_weekly(
            "job_volume", start_date, end_date, tag=tag, job_type=job_type
        )

    def weekly_revenue_by_cohort(
        self,
        start_date: date,
        end_date: date,
        *,
        tag: str | None = None,
        job_type: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._cohort_weekly(
            "revenue", start_date, end_date, tag=tag, job_type=job_type
        )

    def _cohort_weekly(
        self,
        kind: str,
        start_date: date,
        end_date: date,
        *,
        tag: str | None,
        job_type: str | None,
    ) -> list[dict[str, Any]]:
        clean_tag, clean_type = validate_cohort_filters(tag, job_type)
        params = template_query_params(start_date, end_date)
        param_types = {"start_date": "DATE", "end_date": "DATE"}
        if clean_tag is not None:
            template = (
                "weekly_job_volume_by_tag"
                if kind == "job_volume"
                else "weekly_revenue_by_tag"
            )
            params["cohort_tag"] = clean_tag
            param_types["cohort_tag"] = "STRING"
        else:
            template = (
                "weekly_job_volume_by_job_type"
                if kind == "job_volume"
                else "weekly_revenue_by_job_type"
            )
            params["job_type"] = str(clean_type)
            param_types["job_type"] = "STRING"
        return self.execute(render_template(template), params, param_types)
