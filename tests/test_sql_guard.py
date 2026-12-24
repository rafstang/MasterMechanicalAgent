"""Unit tests for the analytics SQL guard."""

from __future__ import annotations

import pytest

from src.agents.MasterMechanicalAgent.analytics.sql_guard import (
    SqlGuardConfig,
    SqlGuardError,
    guard_sql,
)
from src.agents.MasterMechanicalAgent.bigquery_config import (
    BIGQUERY_DATASET_ID,
    BIGQUERY_DATASET_REF,
)


def test_allows_simple_select_and_appends_default_limit():
    guarded = guard_sql("SELECT id FROM jobs")
    assert guarded.sql.endswith("LIMIT 1000")
    assert guarded.limit == 1000
    assert guarded.tables == ("jobs",)
    assert guarded.maximum_bytes_billed == 1_000_000_000


def test_allows_fully_qualified_table_and_existing_limit():
    sql = (
        f"SELECT COUNT(*) AS job_count FROM `{BIGQUERY_DATASET_REF}.jobs` "
        "WHERE work_status = 'complete' LIMIT 25"
    )
    guarded = guard_sql(sql)
    assert guarded.limit == 25
    assert "LIMIT 25" in guarded.sql
    assert guarded.tables == ("jobs",)


def test_allows_dataset_qualified_table():
    guarded = guard_sql(f"SELECT id FROM {BIGQUERY_DATASET_ID}.customers LIMIT 5")
    assert guarded.tables == ("customers",)


def test_allows_cte_and_join():
    sql = """
    WITH weekly AS (
      SELECT DATE(TIMESTAMP(created_at)) AS day, COUNT(*) AS n
      FROM jobs
      GROUP BY day
    )
    SELECT w.day, w.n, t.name
    FROM weekly AS w
    JOIN tags AS t ON TRUE
    LIMIT 50
    """
    guarded = guard_sql(sql)
    assert guarded.tables == ("jobs", "tags")
    assert "weekly" in guarded.cte_names
    assert guarded.limit == 50


def test_allows_unnest_and_nested_structs():
    sql = """
    SELECT j.id
    FROM jobs AS j
    CROSS JOIN UNNEST(j.assigned_employees) AS ae
    JOIN employees AS e ON ae.id = e.id
    LIMIT 10
    """
    guarded = guard_sql(sql)
    assert guarded.tables == ("employees", "jobs")


def test_allows_subquery_against_allowlisted_table():
    sql = """
    SELECT job_count FROM (
      SELECT COUNT(*) AS job_count FROM job_invoices
    )
    LIMIT 1
    """
    guarded = guard_sql(sql)
    assert guarded.tables == ("job_invoices",)


def test_strips_comments_before_validation():
    sql = """
    SELECT id FROM jobs -- staging tables are ignored
    /* do not DROP anything */
    LIMIT 3
    """
    guarded = guard_sql(sql)
    assert guarded.tables == ("jobs",)
    assert guarded.limit == 3


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO jobs (id) VALUES ('x')",
        "UPDATE jobs SET work_status = 'complete'",
        "DELETE FROM jobs WHERE TRUE",
        "DROP TABLE jobs",
        "MERGE jobs USING customers ON TRUE WHEN MATCHED THEN DELETE",
        "CREATE TABLE jobs_copy AS SELECT * FROM jobs",
        "ALTER TABLE jobs ADD COLUMN x STRING",
        "TRUNCATE TABLE jobs",
        "EXPORT DATA OPTIONS(uri='gs://x') AS SELECT * FROM jobs",
        "CALL some_proc()",
        "SELECT id FROM jobs; DROP TABLE jobs",
        "SELECT id FROM jobs; SELECT id FROM customers",
        "SELECT id FROM customers_staging",
        "SELECT id FROM `jobs_staging`",
        f"SELECT id FROM `{BIGQUERY_DATASET_REF}.jobs_staging`",
        "SELECT id FROM other_project.other_dataset.jobs",
        "SELECT id FROM secret_table",
        "SELECT id FROM jobs UNION ALL SELECT id FROM customers_staging",
        "WITH x AS (SELECT id FROM jobs_staging) SELECT id FROM x",
        "SELECT * FROM INFORMATION_SCHEMA.TABLES",
        "SELECT id INTO backup FROM jobs",
        "",
        "   ",
        "EXPLAIN SELECT id FROM jobs",
    ],
)
def test_rejects_unsafe_sql(sql: str):
    with pytest.raises(SqlGuardError):
        guard_sql(sql)


def test_rejects_limit_above_max():
    with pytest.raises(SqlGuardError, match="max_limit"):
        guard_sql("SELECT id FROM jobs LIMIT 10001")


def test_custom_limit_config():
    cfg = SqlGuardConfig(default_limit=10, max_limit=20, maximum_bytes_billed=12345)
    guarded = guard_sql("SELECT id FROM employees", cfg)
    assert guarded.sql.endswith("LIMIT 10")
    assert guarded.maximum_bytes_billed == 12345
    with pytest.raises(SqlGuardError):
        guard_sql("SELECT id FROM employees LIMIT 21", cfg)


def test_rejects_comment_hidden_second_statement():
    with pytest.raises(SqlGuardError):
        guard_sql("SELECT id FROM jobs; -- hide\nDELETE FROM jobs")


def test_allows_trailing_semicolon():
    guarded = guard_sql("SELECT id FROM tags LIMIT 2;")
    assert guarded.limit == 2
    assert guarded.tables == ("tags",)
