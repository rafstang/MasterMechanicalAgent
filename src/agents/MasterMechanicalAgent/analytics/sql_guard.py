"""Code-enforced read-only SQL guard for Master Mechanical analytics queries."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.agents.MasterMechanicalAgent.bigquery_config import (
    BIGQUERY_DATASET_ID,
    BIGQUERY_PROJECT_ID,
)

ALLOWED_TABLES = frozenset(
    {
        "customers",
        "jobs",
        "job_invoices",
        "job_appointments",
        "employees",
        "tags",
        "checklists",
        "sync_metadata",
    }
)

_FORBIDDEN_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "MERGE",
        "CREATE",
        "ALTER",
        "TRUNCATE",
        "EXPORT",
        "CALL",
        "GRANT",
        "REVOKE",
        "EXECUTE",
        "EXEC",
        "DECLARE",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "LOAD",
        "COPY",
        "REPLACE",
        "UPSERT",
        "INTO",
        "EXPLAIN",
        "DESCRIBE",
        "SHOW",
    }
)

_CLAUSE_END = frozenset(
    {
        "WHERE",
        "GROUP",
        "ORDER",
        "LIMIT",
        "HAVING",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "QUALIFY",
        "WINDOW",
        "JOIN",
        "INNER",
        "LEFT",
        "RIGHT",
        "FULL",
        "CROSS",
        "OUTER",
        "ON",
        "USING",
        "SELECT",
        "WITH",
    }
)

_JOIN_PREFIXES = frozenset({"INNER", "LEFT", "RIGHT", "FULL", "CROSS", "OUTER"})

_INT_RE = re.compile(r"^[0-9]+$")


class SqlGuardError(ValueError):
    """Raised when a query violates the analytics SQL policy."""


@dataclass(frozen=True)
class SqlGuardConfig:
    """Configurable limits and allowlists for analytics SQL."""

    allowed_tables: frozenset[str] = ALLOWED_TABLES
    default_limit: int = 1000
    max_limit: int = 10_000
    maximum_bytes_billed: int = 1_000_000_000
    project_id: str = BIGQUERY_PROJECT_ID
    dataset_id: str = BIGQUERY_DATASET_ID


@dataclass(frozen=True)
class GuardedQuery:
    """A query that passed the guard, with enforced LIMIT and cost cap."""

    sql: str
    tables: tuple[str, ...]
    limit: int
    maximum_bytes_billed: int
    cte_names: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str


def guard_sql(sql: str, config: SqlGuardConfig | None = None) -> GuardedQuery:
    """Validate and normalize a read-only analytics query.

    Allows a single ``SELECT`` or ``WITH`` statement against allowlisted
    production tables. Rejects DML/DDL, staging tables, multi-statement SQL,
    and unbounded result sets.
    """
    cfg = config or SqlGuardConfig()
    if cfg.default_limit < 1 or cfg.max_limit < 1:
        raise SqlGuardError("LIMIT configuration must be positive")
    if cfg.default_limit > cfg.max_limit:
        raise SqlGuardError("default_limit cannot exceed max_limit")
    if cfg.maximum_bytes_billed < 1:
        raise SqlGuardError("maximum_bytes_billed must be positive")

    stripped = _strip_comments(sql).strip()
    if not stripped:
        raise SqlGuardError("Query is empty")

    tokens = _tokenize(stripped)
    if not tokens:
        raise SqlGuardError("Query is empty")

    if tokens[-1].kind == "semi":
        tokens = tokens[:-1]
    if any(tok.kind == "semi" for tok in tokens):
        raise SqlGuardError("Multiple SQL statements are not allowed")
    if not tokens:
        raise SqlGuardError("Query is empty")

    first = tokens[0].value.upper()
    if first not in {"SELECT", "WITH"}:
        raise SqlGuardError("Only SELECT or WITH queries are allowed")

    for tok in tokens:
        if tok.kind == "ident" and tok.value.upper() in _FORBIDDEN_KEYWORDS:
            raise SqlGuardError(f"Forbidden SQL keyword: {tok.value.upper()}")

    cte_names = _collect_cte_names(tokens)
    tables = _collect_tables(tokens, cte_names, cfg)
    if not tables and first == "SELECT":
        # SELECT 1 is useless for analytics and can hide metadata probes.
        raise SqlGuardError("Query must reference at least one allowlisted table")

    limited_sql, limit = _enforce_limit(stripped, tokens, cfg)
    return GuardedQuery(
        sql=limited_sql,
        tables=tuple(sorted(set(tables))),
        limit=limit,
        maximum_bytes_billed=cfg.maximum_bytes_billed,
        cte_names=tuple(sorted(cte_names)),
    )


def _strip_comments(sql: str) -> str:
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch in {"'", '"', "`"}:
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                out.append(sql[i])
                if sql[i] == "\\" and quote != "`" and i + 1 < n:
                    out.append(sql[i + 1])
                    i += 2
                    continue
                if sql[i] == quote:
                    if quote != "`" and i + 1 < n and sql[i + 1] == quote:
                        out.append(sql[i + 1])
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _tokenize(sql: str) -> list[_Token]:
    tokens: list[_Token] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch in {"'", '"', "`"}:
            quote = ch
            i += 1
            buf: list[str] = []
            while i < n:
                if sql[i] == "\\" and quote != "`" and i + 1 < n:
                    buf.append(sql[i + 1])
                    i += 2
                    continue
                if sql[i] == quote:
                    if quote != "`" and i + 1 < n and sql[i + 1] == quote:
                        buf.append(quote)
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            else:
                raise SqlGuardError("Unterminated string or quoted identifier")
            kind = "quoted_ident" if quote == "`" else "string"
            tokens.append(_Token(kind, "".join(buf)))
            continue
        if ch == ";":
            tokens.append(_Token("semi", ";"))
            i += 1
            continue
        if ch in "(),.*":
            tokens.append(_Token("punct", ch))
            i += 1
            continue
        if ch.isdigit():
            j = i + 1
            while j < n and (sql[j].isdigit() or sql[j] == "."):
                j += 1
            tokens.append(_Token("number", sql[i:j]))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            tokens.append(_Token("ident", sql[i:j]))
            i = j
            continue
        tokens.append(_Token("other", ch))
        i += 1
    return tokens


def _collect_cte_names(tokens: list[_Token]) -> set[str]:
    names: set[str] = set()
    i = 0
    while i < len(tokens):
        if tokens[i].kind == "ident" and tokens[i].value.upper() == "WITH":
            i = _parse_with_clause(tokens, i + 1, names)
            continue
        i += 1
    return names


def _parse_with_clause(tokens: list[_Token], i: int, names: set[str]) -> int:
    if i < len(tokens) and tokens[i].kind == "ident" and tokens[i].value.upper() == "RECURSIVE":
        i += 1
    while i < len(tokens):
        name_tok = tokens[i]
        if name_tok.kind not in {"ident", "quoted_ident"}:
            break
        names.add(name_tok.value.lower())
        i += 1
        if i < len(tokens) and tokens[i].kind == "punct" and tokens[i].value == "(":
            i = _skip_balanced(tokens, i)
        if i >= len(tokens) or tokens[i].kind != "ident" or tokens[i].value.upper() != "AS":
            raise SqlGuardError("Malformed WITH clause")
        i += 1
        if i >= len(tokens) or tokens[i].kind != "punct" or tokens[i].value != "(":
            raise SqlGuardError("Malformed WITH clause")
        i = _skip_balanced(tokens, i)
        if i < len(tokens) and tokens[i].kind == "punct" and tokens[i].value == ",":
            i += 1
            continue
        break
    return i


def _skip_balanced(tokens: list[_Token], i: int) -> int:
    if i >= len(tokens) or tokens[i].value != "(":
        raise SqlGuardError("Expected '('")
    depth = 0
    while i < len(tokens):
        if tokens[i].kind == "punct" and tokens[i].value == "(":
            depth += 1
        elif tokens[i].kind == "punct" and tokens[i].value == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise SqlGuardError("Unbalanced parentheses")


def _collect_tables(
    tokens: list[_Token], cte_names: set[str], cfg: SqlGuardConfig
) -> list[str]:
    tables: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.kind == "ident" and tok.value.upper() == "FROM":
            i, found = _parse_from_list(tokens, i + 1, cte_names, cfg)
            tables.extend(found)
            continue
        if tok.kind == "ident" and tok.value.upper() == "JOIN":
            i, found = _parse_table_ref(tokens, i + 1, cte_names, cfg)
            tables.extend(found)
            continue
        i += 1
    return tables


def _parse_from_list(
    tokens: list[_Token],
    i: int,
    cte_names: set[str],
    cfg: SqlGuardConfig,
) -> tuple[int, list[str]]:
    tables: list[str] = []
    while i < len(tokens):
        i, found = _parse_table_ref(tokens, i, cte_names, cfg)
        tables.extend(found)
        if i < len(tokens) and tokens[i].kind == "punct" and tokens[i].value == ",":
            i += 1
            continue
        break
    return i, tables


def _parse_table_ref(
    tokens: list[_Token],
    i: int,
    cte_names: set[str],
    cfg: SqlGuardConfig,
) -> tuple[int, list[str]]:
    while i < len(tokens) and tokens[i].kind == "ident" and tokens[i].value.upper() in _JOIN_PREFIXES:
        i += 1
    if i < len(tokens) and tokens[i].kind == "ident" and tokens[i].value.upper() == "JOIN":
        i += 1
    if i >= len(tokens):
        raise SqlGuardError("Expected table reference")

    if tokens[i].kind == "ident" and tokens[i].value.upper() == "UNNEST":
        i += 1
        if i < len(tokens) and tokens[i].kind == "punct" and tokens[i].value == "(":
            i = _skip_balanced(tokens, i)
        i = _skip_optional_alias(tokens, i)
        return i, []

    if tokens[i].kind == "punct" and tokens[i].value == "(":
        # Leave the subquery body visible so nested FROM/JOIN are scanned.
        return i + 1, []

    parts, i = _read_qualified_name(tokens, i)
    i = _skip_optional_alias(tokens, i)
    table = _validate_table_parts(parts, cte_names, cfg)
    return i, [table] if table else []


def _read_qualified_name(tokens: list[_Token], i: int) -> tuple[list[str], int]:
    parts: list[str] = []
    while i < len(tokens):
        tok = tokens[i]
        if tok.kind == "quoted_ident" and "." in tok.value:
            parts.extend(part for part in tok.value.split(".") if part)
            i += 1
            break
        if tok.kind in {"ident", "quoted_ident"}:
            parts.append(tok.value)
            i += 1
            if (
                i + 1 < len(tokens)
                and tokens[i].kind == "punct"
                and tokens[i].value == "."
                and tokens[i + 1].kind in {"ident", "quoted_ident"}
            ):
                i += 1
                continue
            break
        break
    if not parts:
        raise SqlGuardError("Expected table name")
    return parts, i


def _skip_optional_alias(tokens: list[_Token], i: int) -> int:
    if i < len(tokens) and tokens[i].kind == "ident" and tokens[i].value.upper() == "AS":
        i += 1
        if i < len(tokens) and tokens[i].kind in {"ident", "quoted_ident"}:
            return i + 1
        raise SqlGuardError("Expected alias after AS")
    if (
        i < len(tokens)
        and tokens[i].kind in {"ident", "quoted_ident"}
        and tokens[i].value.upper() not in _CLAUSE_END
        and tokens[i].value.upper() not in _JOIN_PREFIXES
    ):
        return i + 1
    return i


def _validate_table_parts(
    parts: list[str], cte_names: set[str], cfg: SqlGuardConfig
) -> str | None:
    lowered = [p.lower() for p in parts]
    table = lowered[-1]
    if table.endswith("_staging") or any(p.endswith("_staging") for p in lowered):
        raise SqlGuardError(f"Staging tables are not allowed: {parts[-1]}")
    if any(p == "information_schema" for p in lowered):
        raise SqlGuardError("INFORMATION_SCHEMA is not allowed")

    if len(lowered) == 1:
        if table in cte_names:
            return None
        if table not in cfg.allowed_tables:
            raise SqlGuardError(f"Table is not allowlisted: {parts[-1]}")
        return table

    if len(lowered) == 2:
        dataset, table_name = lowered
        if dataset != cfg.dataset_id.lower():
            raise SqlGuardError(f"Dataset is not allowlisted: {parts[0]}")
        if table_name not in cfg.allowed_tables:
            raise SqlGuardError(f"Table is not allowlisted: {parts[-1]}")
        return table_name

    if len(lowered) == 3:
        project, dataset, table_name = lowered
        if project != cfg.project_id.lower() or dataset != cfg.dataset_id.lower():
            raise SqlGuardError(
                f"Table reference is outside the allowlisted dataset: {'.'.join(parts)}"
            )
        if table_name not in cfg.allowed_tables:
            raise SqlGuardError(f"Table is not allowlisted: {parts[-1]}")
        return table_name

    raise SqlGuardError(f"Unsupported table reference: {'.'.join(parts)}")


def _enforce_limit(
    sql: str, tokens: list[_Token], cfg: SqlGuardConfig
) -> tuple[str, int]:
    depth = 0
    limit_value: int | None = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.kind == "punct" and tok.value == "(":
            depth += 1
        elif tok.kind == "punct" and tok.value == ")":
            depth = max(0, depth - 1)
        elif (
            depth == 0
            and tok.kind == "ident"
            and tok.value.upper() == "LIMIT"
        ):
            if i + 1 >= len(tokens) or tokens[i + 1].kind != "number":
                raise SqlGuardError("LIMIT must be an integer literal")
            raw = tokens[i + 1].value
            if not _INT_RE.match(raw):
                raise SqlGuardError("LIMIT must be an integer literal")
            limit_value = int(raw)
            if limit_value < 1:
                raise SqlGuardError("LIMIT must be at least 1")
            if limit_value > cfg.max_limit:
                raise SqlGuardError(
                    f"LIMIT {limit_value} exceeds max_limit {cfg.max_limit}"
                )
        i += 1

    cleaned = sql.rstrip().rstrip(";").rstrip()
    if limit_value is None:
        return f"{cleaned} LIMIT {cfg.default_limit}", cfg.default_limit
    return cleaned, limit_value
