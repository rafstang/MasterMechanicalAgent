"""Tests for the Phase 2 analytics data layer."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from src.agents.MasterMechanicalAgent.analytics.data_source import (
    TECHNICIAN_TURNAROUND_COLUMNS,
    WEEKLY_JOB_VOLUME_COLUMNS,
    WEEKLY_RECEIVABLES_COLUMNS,
    WEEKLY_REVENUE_COLUMNS,
    BigQueryAnalyticsDataSource,
    FixtureAnalyticsDataSource,
)
from src.agents.MasterMechanicalAgent.analytics.sql_guard import (
    SqlGuardError,
    guard_sql,
)
from src.agents.MasterMechanicalAgent.analytics.sql_templates import (
    PII_COLUMNS,
    TEMPLATE_SQL,
    render_template,
)
from src.agents.MasterMechanicalAgent.bigquery_config import BIGQUERY_DATASET_REF

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_hvac"
START = date(2024, 1, 1)
END = date(2026, 12, 21)
AS_OF = date(2026, 12, 20)


class _FakeQueryJob:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def result(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeBigQueryClient:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or [
            {"week_start": date(2024, 1, 1), "job_count": 12},
        ]
        self.calls: list[dict[str, Any]] = []

    def query(self, sql: str, job_config: Any = None) -> _FakeQueryJob:
        self.calls.append({"sql": sql, "job_config": job_config})
        return _FakeQueryJob(self.rows)


def _load_fixture(name: str) -> Any:
    return json.loads((FIXTURE_DIR / name).read_text())


def test_fixture_metadata_is_synthetic_and_covers_two_years():
    meta = _load_fixture("metadata.json")
    assert meta["synthetic"] is True
    assert meta["pii"] is False
    assert meta["seed"] == 42
    assert meta["amounts_unit"] == "cents"
    start = date.fromisoformat(meta["date_range"]["start"])
    end = date.fromisoformat(meta["date_range"]["end"])
    assert (end - start).days >= 730
    assert meta["promo"]["tag"] == "spring-ac-tuneup-2025"


def test_fixture_rows_match_production_schema_shapes():
    customers = _load_fixture("customers.json")
    jobs = _load_fixture("jobs.json")
    invoices = _load_fixture("job_invoices.json")
    appointments = _load_fixture("job_appointments.json")
    employees = _load_fixture("employees.json")
    tags = _load_fixture("tags.json")

    customer = customers[0]
    assert customer["id"].startswith("SYN-CUST-")
    assert customer["email"].endswith("@example.invalid")
    assert customer["company_name"] == "Master Mechanical"
    assert isinstance(customer["created_at"], str)
    assert "T" in customer["created_at"]
    assert isinstance(customer["addresses"], list)
    assert customer["addresses"][0]["state"] == "AZ"
    assert set(customer["phones"]) == {"mobile_number", "home_number", "work_number"}

    job = jobs[0]
    assert isinstance(job["created_at"], str)
    assert isinstance(job["total_amount"], (int, float))
    assert job["total_amount"] >= 100  # stored as cents
    assert "outstanding_balance" in job
    assert set(job["job_fields"]) == {"job_type", "business_unit"}
    assert "id" in job["customer"]
    assert isinstance(job["assigned_employees"], list)
    assert isinstance(job["tags"], list)
    assert set(job["work_timestamps"]) == {
        "started_at",
        "completed_at",
        "on_my_way_at",
    }

    invoice = invoices[0]
    assert invoice["job_id"] == job["id"] or invoice["job_id"].startswith("SYN-JOB-")
    assert isinstance(invoice["created_at"], str)
    assert invoice["total"] >= 100

    appointment = appointments[0]
    assert appointment["job_id"].startswith("SYN-JOB-")
    assert "start_time" in appointment
    assert isinstance(appointment["dispatched_employees_ids"], list)

    assert employees[0]["id"].startswith("SYN-EMP-")
    assert tags[0]["name"]
    assert any(tag["name"] == "spring-ac-tuneup-2025" for tag in tags)


def test_sql_guard_allows_templates_and_rejects_staging():
    for sql in TEMPLATE_SQL.values():
        guarded = guard_sql(sql)
        assert guarded.tables
        assert "LIMIT" in guarded.sql.upper()
    with pytest.raises(SqlGuardError):
        guard_sql(f"SELECT id FROM `{BIGQUERY_DATASET_REF}.jobs_staging` LIMIT 5")
    with pytest.raises(SqlGuardError):
        guard_sql("DELETE FROM jobs WHERE TRUE")


def test_template_rendering_is_aggregate_only_and_parameterized():
    volume = render_template("weekly_job_volume")
    revenue = render_template("weekly_revenue")
    receivables = render_template("weekly_receivables")
    turnaround = render_template("technician_turnaround")

    for sql in (volume, revenue, receivables, turnaround):
        assert "@start_date" in sql
        assert "@end_date" in sql
        lowered = sql.lower()
        for pii in PII_COLUMNS:
            assert pii not in lowered
        assert "select *" not in lowered

    assert "count(*)" in volume.lower()
    assert "/ 100" in revenue
    assert "revenue_dollars" in revenue
    assert "@as_of_date" in receivables
    assert "aging_90_plus_dollars" in receivables
    assert "technician_id" in turnaround
    assert "avg_turnaround_minutes" in turnaround
    with pytest.raises(KeyError):
        render_template("not_a_template")


def test_fixture_weekly_job_volume_schema_and_seasonality():
    source = FixtureAnalyticsDataSource(FIXTURE_DIR)
    rows = source.weekly_job_volume(START, END)
    assert len(rows) >= 104
    assert tuple(rows[0]) == WEEKLY_JOB_VOLUME_COLUMNS
    summer = [
        row["job_count"]
        for row in rows
        if row["week_start"][5:7] in {"06", "07", "08"}
    ]
    winter = [
        row["job_count"]
        for row in rows
        if row["week_start"][5:7] in {"12", "01", "02"}
    ]
    assert sum(summer) / len(summer) > sum(winter) / len(winter)
    for row in rows:
        assert PII_COLUMNS.isdisjoint(row)


def test_fixture_weekly_revenue_converts_cents_to_dollars():
    source = FixtureAnalyticsDataSource(FIXTURE_DIR)
    jobs = _load_fixture("jobs.json")
    rows = source.weekly_revenue(START, END)
    assert tuple(rows[0]) == WEEKLY_REVENUE_COLUMNS
    first_week = rows[0]["week_start"]
    cents = 0.0
    for job in jobs:
        created = date.fromisoformat(str(job["created_at"])[:10])
        week = created.fromordinal(created.toordinal() - created.weekday())
        if week.isoformat() == first_week:
            cents += float(job["total_amount"])
    assert rows[0]["revenue_dollars"] == round(cents / 100.0, 2)
    assert rows[0]["revenue_dollars"] < cents
    for row in rows:
        assert PII_COLUMNS.isdisjoint(row)


def test_fixture_receivables_include_aging_and_no_pii():
    source = FixtureAnalyticsDataSource(FIXTURE_DIR)
    rows = source.weekly_receivables(START, END, AS_OF)
    assert tuple(rows[0]) == WEEKLY_RECEIVABLES_COLUMNS
    assert any(row["outstanding_dollars"] > 0 for row in rows)
    assert any(row["aging_90_plus_dollars"] > 0 for row in rows)
    assert any(row["collected_dollars"] > 0 for row in rows)
    for row in rows:
        aged = (
            row["aging_0_30_dollars"]
            + row["aging_31_60_dollars"]
            + row["aging_61_90_dollars"]
            + row["aging_90_plus_dollars"]
        )
        assert aged == pytest.approx(row["outstanding_dollars"])
        assert PII_COLUMNS.isdisjoint(row)


def test_fixture_technician_turnaround_schema():
    source = FixtureAnalyticsDataSource(FIXTURE_DIR)
    rows = source.technician_turnaround(START, END)
    assert len(rows) == 8
    assert tuple(rows[0]) == TECHNICIAN_TURNAROUND_COLUMNS
    minutes = [row["avg_turnaround_minutes"] for row in rows]
    assert min(minutes) > 0
    assert max(minutes) > min(minutes)
    for row in rows:
        assert row["technician_id"].startswith("SYN-EMP-")
        assert PII_COLUMNS.isdisjoint(row)


def test_fixture_promo_window_is_visible_in_jobs():
    jobs = _load_fixture("jobs.json")
    treated = [
        job
        for job in jobs
        if "spring-ac-tuneup-2025" in job["tags"]
    ]
    assert treated
    assert all(
        job["job_fields"]["job_type"] == "cooling_maintenance" for job in treated
    )
    promo_weeks = FixtureAnalyticsDataSource(FIXTURE_DIR).weekly_job_volume(
        date(2025, 3, 3), date(2025, 5, 26)
    )
    baseline_weeks = FixtureAnalyticsDataSource(FIXTURE_DIR).weekly_job_volume(
        date(2024, 3, 4), date(2024, 5, 27)
    )
    promo_avg = sum(row["job_count"] for row in promo_weeks) / len(promo_weeks)
    baseline_avg = sum(row["job_count"] for row in baseline_weeks) / len(baseline_weeks)
    assert promo_avg > baseline_avg


def test_bigquery_source_enforces_guard_and_bytes_billed():
    client = _FakeBigQueryClient()
    source = BigQueryAnalyticsDataSource(
        client=client,
        maximum_bytes_billed=50_000_000,
    )
    rows = source.weekly_job_volume(START, END)
    assert rows[0]["week_start"] == "2024-01-01"
    assert rows[0]["job_count"] == 12
    assert len(client.calls) == 1
    call = client.calls[0]
    assert "LIMIT" in call["sql"].upper()
    assert call["job_config"].maximum_bytes_billed == 50_000_000
    param_names = {param.name for param in call["job_config"].query_parameters}
    assert param_names == {"start_date", "end_date"}


def test_bigquery_source_rejects_unsafe_sql_before_client_call():
    client = _FakeBigQueryClient()
    source = BigQueryAnalyticsDataSource(client=client)
    with pytest.raises(SqlGuardError):
        source.execute("DROP TABLE jobs")
    with pytest.raises(SqlGuardError):
        source.execute(f"SELECT id FROM `{BIGQUERY_DATASET_REF}.customers_staging`")
    assert client.calls == []


def test_bigquery_receivables_passes_as_of_parameter():
    client = _FakeBigQueryClient(
        rows=[
            {
                "week_start": "2024-01-01",
                "invoice_count": 3,
                "invoiced_dollars": 10.0,
                "collected_dollars": 8.0,
                "outstanding_dollars": 2.0,
                "aging_0_30_dollars": 2.0,
                "aging_31_60_dollars": 0.0,
                "aging_61_90_dollars": 0.0,
                "aging_90_plus_dollars": 0.0,
            }
        ]
    )
    source = BigQueryAnalyticsDataSource(client=client)
    rows = source.weekly_receivables(START, END, AS_OF)
    assert rows[0]["outstanding_dollars"] == 2.0
    names = {param.name for param in client.calls[0]["job_config"].query_parameters}
    assert names == {"start_date", "end_date", "as_of_date"}


def test_analytics_modules_import_without_gcp_credentials(monkeypatch):
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    from src.agents.MasterMechanicalAgent.analytics import (
        FixtureAnalyticsDataSource as ImportedFixtureSource,
    )

    source = ImportedFixtureSource(FIXTURE_DIR)
    assert source.weekly_job_volume(date(2024, 6, 1), date(2024, 6, 8))
