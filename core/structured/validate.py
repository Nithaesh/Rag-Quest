"""Layered SQL AST, allowlist, parameter-binding, and resource-limit validation (Division 3)."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Sequence

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# Silence sqlglot's stdout/logger warnings on fallback Command nodes; validator rejects them explicitly.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

DEFAULT_MAX_ROWS = 100
ABSOLUTE_MAX_ROWS = 500
MAX_SQL_LENGTH = 8000
MAX_PARAMS = 100
MAX_JOINS = 5
MAX_CTES = 3
MAX_SUBQUERIES = 3

_PROHIBITED_AST_CLASSES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for name in (
        "Insert",
        "Update",
        "Delete",
        "Drop",
        "Create",
        "Alter",
        "Command",
        "Pragma",
        "Attach",
        "Detach",
        "Install",
        "Set",
        "Copy",
        "Use",
        "Transaction",
        "Commit",
        "Rollback",
        "Merge",
        "Grant",
        "Revoke",
        "Show",
        "Describe",
        "Explain",
        "TruncateTable",
        "Analyze",
        "LoadData",
        "Export",
        "GenerateSeries",
        "ReadCSV",
        "Anonymous",
    )
    if (cls := getattr(exp, name, None)) is not None
)

_ALLOWED_FUNC_CLASSES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for name in (
        "Count",
        "Sum",
        "Avg",
        "Min",
        "Max",
        "Coalesce",
        "Nullif",
        "Abs",
        "Round",
        "Cast",
        "TryCast",
        "Lower",
        "Upper",
        "Trim",
        "Length",
        "Substring",
        "DateTrunc",
        "Extract",
        "TimeToStr",
        "StrToTime",
        "Case",
        "If",
    )
    if (cls := getattr(exp, name, None)) is not None
)

_ALLOWED_FUNC_NAMES = {
    "count",
    "sum",
    "avg",
    "min",
    "max",
    "coalesce",
    "nullif",
    "ifnull",
    "abs",
    "round",
    "cast",
    "try_cast",
    "lower",
    "upper",
    "trim",
    "length",
    "substr",
    "substring",
    "date_trunc",
    "extract",
    "strftime",
    "case",
    "if",
}

_AGGREGATE_FUNC_NAMES = {"count", "sum", "avg", "min", "max"}

_PROHIBITED_KEYWORD_RE = re.compile(
    r"\b(ATTACH|DETACH|INSTALL|LOAD|PRAGMA|COPY|EXPORT|IMPORT|CALL|EXECUTE|EXEC|SYSTEM)\b",
    re.IGNORECASE,
)


class SQLValidationError(ValueError):
    """Raised when a SQL statement or its parameters fail security or schema validation."""

    def __init__(self, message: str, code: str = "SQL_VALIDATION_ERROR") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ValidatedSQL:
    """Validated, normalized, bounded SQL statement ready for read-only execution."""

    original_sql: str
    normalized_sql: str
    params: list[Any]
    referenced_tables: list[str]
    is_aggregate: bool
    effective_limit: int
    has_group_by: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_sql": self.original_sql,
            "normalized_sql": self.normalized_sql,
            "params": list(self.params),
            "referenced_tables": list(self.referenced_tables),
            "is_aggregate": self.is_aggregate,
            "effective_limit": self.effective_limit,
            "has_group_by": self.has_group_by,
        }


def _scan_lexical_safety(sql: str) -> str:
    """Reject comments, control chars, NUL bytes, and multiple statements outside string literals."""
    if not isinstance(sql, str):
        raise SQLValidationError("SQL must be a string.", code="INVALID_SQL_TYPE")
    if "\x00" in sql:
        raise SQLValidationError("SQL must not contain NUL bytes.", code="INVALID_SQL_CHAR")
    stripped = sql.strip()
    if not stripped:
        raise SQLValidationError("SQL statement is empty.", code="EMPTY_SQL")
    if len(stripped) > MAX_SQL_LENGTH:
        raise SQLValidationError(f"SQL exceeds maximum length ({MAX_SQL_LENGTH} chars).", code="SQL_TOO_LONG")

    in_single = False
    in_double = False
    semicolon_positions: list[int] = []
    unquoted_chars: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        nxt = stripped[i + 1] if i + 1 < n else ""
        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "'":
            in_single = True
            unquoted_chars.append(" ")
            i += 1
            continue
        if ch == '"':
            in_double = True
            unquoted_chars.append(" ")
            i += 1
            continue
        if ch == "-" and nxt == "-":
            raise SQLValidationError("SQL line comments ('--') are prohibited.", code="SQL_COMMENT_PROHIBITED")
        if ch == "/" and nxt == "*":
            raise SQLValidationError("SQL block comments ('/* ... */') are prohibited.", code="SQL_COMMENT_PROHIBITED")
        if ch == ";":
            semicolon_positions.append(i)
        unquoted_chars.append(ch)
        i += 1

    if in_single or in_double:
        raise SQLValidationError("Unterminated quoted literal in SQL.", code="MALFORMED_SQL")

    if len(semicolon_positions) > 1 or (semicolon_positions and semicolon_positions[0] != n - 1):
        raise SQLValidationError("Multiple SQL statements are prohibited.", code="MULTI_STATEMENT_PROHIBITED")

    if semicolon_positions and semicolon_positions[0] == n - 1:
        stripped = stripped[:-1].rstrip()

    unquoted_sql = "".join(unquoted_chars)
    kw_match = _PROHIBITED_KEYWORD_RE.search(unquoted_sql)
    if kw_match:
        raise SQLValidationError(
            f"Prohibited administrative or external SQL keyword: '{kw_match.group(1).upper()}'.",
            code="PROHIBITED_KEYWORD",
        )
    return stripped


def _validate_params(params: Sequence[Any] | None) -> list[Any]:
    if params is None:
        return []
    if isinstance(params, (str, bytes, dict)):
        raise SQLValidationError("Parameters must be a sequence (list/tuple), not string/bytes/dict.", code="INVALID_PARAMS")
    if len(params) > MAX_PARAMS:
        raise SQLValidationError(f"Parameter count ({len(params)}) exceeds maximum ({MAX_PARAMS}).", code="PARAM_LIMIT_EXCEEDED")
    clean: list[Any] = []
    for idx, val in enumerate(params):
        if val is None or isinstance(val, (bool, int, str)):
            clean.append(val)
        elif isinstance(val, float):
            if math.isnan(val) or math.isinf(val):
                raise SQLValidationError(f"Parameter at index {idx} is non-finite float.", code="INVALID_PARAM_VALUE")
            clean.append(val)
        elif isinstance(val, Decimal):
            if not val.is_finite():
                raise SQLValidationError(f"Parameter at index {idx} is non-finite Decimal.", code="INVALID_PARAM_VALUE")
            clean.append(str(val))
        else:
            raise SQLValidationError(
                f"Unsupported parameter type at index {idx}: {type(val).__name__}.",
                code="INVALID_PARAM_TYPE",
            )
    return clean


def _collect_select_aliases(select_node: exp.Select) -> set[str]:
    aliases: set[str] = set()
    for expr in select_node.expressions:
        if isinstance(expr, exp.Alias):
            aliases.add(expr.alias.lower())
    return aliases


_COMPARISON_PREDICATES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for cls in (
        exp.EQ,
        exp.NEQ,
        exp.GT,
        exp.GTE,
        exp.LT,
        exp.LTE,
        exp.Like,
        exp.ILike,
        getattr(exp, "Glob", None),
        getattr(exp, "SimilarTo", None),
        getattr(exp, "RegexpLike", None),
        getattr(exp, "RegexpILike", None),
        exp.In,
        exp.Between,
    )
    if cls is not None
)


def _validate_select_tree(
    node: exp.Expression,
    allowed_schema: dict[str, set[str]],
    *,
    allow_select_star: bool,
    require_bound_filters: bool,
    outer_ctes: dict[str, set[str]] | None = None,
) -> tuple[set[str], bool, bool]:
    """Recursively validate Select/Union AST nodes, tables, columns, joins, and predicates."""
    if isinstance(node, exp.Union):
        left_tbls, left_agg, left_grp = _validate_select_tree(
            node.left,
            allowed_schema,
            allow_select_star=allow_select_star,
            require_bound_filters=require_bound_filters,
            outer_ctes=outer_ctes,
        )
        right_tbls, right_agg, right_grp = _validate_select_tree(
            node.right,
            allowed_schema,
            allow_select_star=allow_select_star,
            require_bound_filters=require_bound_filters,
            outer_ctes=outer_ctes,
        )
        return left_tbls | right_tbls, (left_agg or right_agg), (left_grp or right_grp)

    if not isinstance(node, exp.Select):
        raise SQLValidationError(
            f"Only SELECT/UNION queries are permitted; found '{type(node).__name__}'.",
            code="PROHIBITED_STATEMENT",
        )

    referenced_tables: set[str] = set()
    cte_schemas: dict[str, set[str]] = dict(outer_ctes or {})
    with_clause = node.args.get("with_") or node.args.get("with")
    if isinstance(with_clause, exp.With):
        ctes = with_clause.expressions
        if len(ctes) > MAX_CTES:
            raise SQLValidationError(f"Too many CTEs ({len(ctes)} > {MAX_CTES}).", code="RESOURCE_LIMIT_CTES")
        for cte in ctes:
            cte_name = cte.alias_or_name.lower()
            cte_tbls, _, _ = _validate_select_tree(
                cte.this,
                allowed_schema,
                allow_select_star=allow_select_star,
                require_bound_filters=require_bound_filters,
                outer_ctes=cte_schemas,
            )
            referenced_tables.update(cte_tbls)
            cte_cols: set[str] = set()
            if isinstance(cte.this, exp.Select):
                for proj in cte.this.expressions:
                    if isinstance(proj, exp.Alias):
                        cte_cols.add(proj.alias.lower())
                    elif isinstance(proj, exp.Column):
                        cte_cols.add(proj.name.lower())
            cte_schemas[cte_name] = cte_cols

    alias_to_source: dict[str, str] = {}

    from_clause = node.args.get("from_") or node.args.get("from")
    joins = list(node.args.get("joins") or [])
    if len(joins) > MAX_JOINS:
        raise SQLValidationError(f"Too many JOINs ({len(joins)} > {MAX_JOINS}).", code="RESOURCE_LIMIT_JOINS")

    table_sources: list[exp.Expression] = []
    if isinstance(from_clause, exp.From) and from_clause.this is not None:
        table_sources.append(from_clause.this)
    for j in joins:
        if (j.args.get("kind") or "").upper() == "CROSS":
            raise SQLValidationError("CROSS JOIN is prohibited to prevent Cartesian resource exhaustion.", code="PROHIBITED_CROSS_JOIN")
        if j.args.get("on") is None and j.args.get("using") is None and not j.args.get("kind"):
            raise SQLValidationError("Unconditional implicit/Cartesian JOIN without ON/USING is prohibited.", code="PROHIBITED_CARTESIAN_JOIN")
        if j.this is not None:
            table_sources.append(j.this)

    if not table_sources:
        raise SQLValidationError("Queries must reference an allowlisted table.", code="NO_TABLE_SPECIFIED")

    for src in table_sources:
        if isinstance(src, exp.Subquery):
            sub_tbls, _, _ = _validate_select_tree(
                src.this,
                allowed_schema,
                allow_select_star=allow_select_star,
                require_bound_filters=require_bound_filters,
                outer_ctes=cte_schemas,
            )
            referenced_tables.update(sub_tbls)
            sub_alias = src.alias_or_name.lower()
            if sub_alias and isinstance(src.this, exp.Select):
                sub_cols = {
                    (p.alias.lower() if isinstance(p, exp.Alias) else p.name.lower())
                    for p in src.this.expressions
                    if isinstance(p, (exp.Alias, exp.Column))
                }
                cte_schemas[sub_alias] = sub_cols
                alias_to_source[sub_alias] = sub_alias
            continue

        if not isinstance(src, exp.Table):
            raise SQLValidationError(
                f"Unsafe table expression '{type(src).__name__}' is prohibited.",
                code="PROHIBITED_TABLE_EXPRESSION",
            )
        if not isinstance(src.this, exp.Identifier):
            raise SQLValidationError(
                "Table references must be plain identifiers; file literals or table functions are prohibited.",
                code="PROHIBITED_TABLE_FUNCTION",
            )
        if src.args.get("catalog") or (src.db and src.db.lower() != "main"):
            raise SQLValidationError(
                f"External or system schema qualifier '{src.db or src.catalog}' is prohibited.",
                code="PROHIBITED_SCHEMA",
            )
        tname = src.name.lower()
        if tname not in allowed_schema and tname not in cte_schemas:
            raise SQLValidationError(
                f"Table '{src.name}' is not in the approved schema allowlist.",
                code="UNAUTHORIZED_TABLE",
            )
        if tname in allowed_schema:
            referenced_tables.add(tname)
        alias = src.alias_or_name.lower() or tname
        alias_to_source[alias] = tname

    # Validate subqueries inside expressions
    subqueries = [s for s in node.find_all(exp.Subquery) if s.parent is not None and not isinstance(s.parent, (exp.From, exp.Join))]
    if len(subqueries) > MAX_SUBQUERIES:
        raise SQLValidationError(f"Too many nested subqueries ({len(subqueries)} > {MAX_SUBQUERIES}).", code="RESOURCE_LIMIT_SUBQUERIES")
    for sub in subqueries:
        sub_tbls, _, _ = _validate_select_tree(
            sub.this,
            allowed_schema,
            allow_select_star=allow_select_star,
            require_bound_filters=require_bound_filters,
            outer_ctes=cte_schemas,
        )
        referenced_tables.update(sub_tbls)

    # Validate SELECT * usage (COUNT(*) allowed; bare SELECT * rejected unless opted in)
    if not allow_select_star:
        for star in node.find_all(exp.Star):
            # Ignore stars inside nested subqueries already checked above
            if star.find_ancestor(exp.Select) is not node:
                continue
            if not isinstance(star.parent, exp.Count):
                raise SQLValidationError("Unbounded 'SELECT *' is prohibited; specify explicit columns.", code="SELECT_STAR_PROHIBITED")

    # Validate columns within this SELECT scope
    select_aliases = _collect_select_aliases(node)
    in_scope_columns: set[str] = set()
    for src_name in alias_to_source.values():
        if src_name in allowed_schema:
            in_scope_columns.update(allowed_schema[src_name])
        elif src_name in cte_schemas:
            in_scope_columns.update(cte_schemas[src_name])

    for col in node.find_all(exp.Column):
        if col.find_ancestor(exp.Select) is not node:
            continue
        cname = col.name.lower()
        table_qual = col.table.lower() if col.table else ""
        if table_qual:
            if table_qual not in alias_to_source:
                raise SQLValidationError(f"Unknown table alias '{col.table}' in column '{col.sql()}'.", code="UNKNOWN_TABLE_ALIAS")
            target_src = alias_to_source[table_qual]
            valid_cols = allowed_schema.get(target_src) or cte_schemas.get(target_src, set())
            if cname not in valid_cols:
                raise SQLValidationError(f"Column '{col.name}' is not allowed on '{target_src}'.", code="UNAUTHORIZED_COLUMN")
        else:
            in_order_or_group = col.find_ancestor(exp.Order, exp.Group, exp.Having) is not None
            if cname not in in_scope_columns and not (in_order_or_group and cname in select_aliases):
                raise SQLValidationError(f"Column '{col.name}' is not in the approved columns for the queried tables.", code="UNAUTHORIZED_COLUMN")

    # Validate filter literals if parameter binding is required
    if require_bound_filters:
        for clause_type in (exp.Where, exp.Having):
            clause = node.find(clause_type)
            if clause is None or clause.find_ancestor(exp.Select) is not node:
                continue
            for bool_lit in clause.find_all(exp.Boolean):
                if bool_lit.find_ancestor(exp.Select) is node and isinstance(bool_lit.parent, (exp.Where, exp.Having, exp.And, exp.Or, exp.Not)):
                    raise SQLValidationError("Constant boolean filter predicates are prohibited.", code="CONSTANT_FILTER_PROHIBITED")
            for cmp_node in clause.find_all(*_COMPARISON_PREDICATES):
                if cmp_node.find_ancestor(exp.Select) is not node:
                    continue
                # Reject constant tautologies like 1=1 or 'a'='a'
                sides = [cmp_node.left, cmp_node.right] if hasattr(cmp_node, "left") else []
                if len(sides) == 2 and all(isinstance(s, exp.Literal) for s in sides):
                    raise SQLValidationError("Constant literal comparisons (e.g., 1=1) are prohibited.", code="CONSTANT_FILTER_PROHIBITED")
                for lit in cmp_node.find_all(exp.Literal):
                    if lit.find_ancestor(exp.Select) is not node:
                        continue
                    if lit.is_string or (lit.is_number and str(lit.this) not in {"0", "1"}):
                        raise SQLValidationError(
                            "Filter literals must use '?' parameter binding instead of inline values.",
                            code="UNBOUND_FILTER_LITERAL",
                        )
            for bare_lit in clause.find_all(exp.Literal):
                if bare_lit.find_ancestor(exp.Select) is node and isinstance(bare_lit.parent, (exp.Where, exp.Having, exp.And, exp.Or, exp.Not)):
                    raise SQLValidationError("Bare constant filter literals are prohibited.", code="CONSTANT_FILTER_PROHIBITED")

    # Detect aggregate functions in this SELECT
    is_agg = False
    for func in node.find_all(exp.Func):
        if func.find_ancestor(exp.Select) is not node:
            continue
        fname = func.sql_name().lower()
        if fname in _AGGREGATE_FUNC_NAMES:
            is_agg = True

    has_group_by = node.args.get("group") is not None
    return referenced_tables, is_agg, has_group_by


def validate_sql(
    sql: str,
    allowed_schema: dict[str, set[str]],
    params: Sequence[Any] | None = None,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    allow_select_star: bool = False,
    require_bound_filters: bool = True,
) -> ValidatedSQL:
    """Parse, AST-validate, parameter-validate, and bound a SQL query against allowed_schema."""
    if not allowed_schema:
        raise SQLValidationError("Allowed schema is empty.", code="EMPTY_SCHEMA_ALLOWLIST")

    normalized_schema = {k.lower(): {c.lower() for c in cols} for k, cols in allowed_schema.items()}
    bounded_max = max(1, min(int(max_rows), ABSOLUTE_MAX_ROWS))
    clean_params = _validate_params(params)
    cleaned_sql = _scan_lexical_safety(sql)

    try:
        parsed_list = sqlglot.parse(cleaned_sql, read="duckdb")
    except ParseError as exc:
        raise SQLValidationError(f"SQL syntax error: {exc}", code="MALFORMED_SQL") from exc

    if len(parsed_list) != 1 or parsed_list[0] is None:
        raise SQLValidationError("Exactly one SQL statement is required.", code="MULTI_STATEMENT_PROHIBITED")

    ast = parsed_list[0]
    if not isinstance(ast, (exp.Select, exp.Union)):
        raise SQLValidationError(
            f"Statement type '{type(ast).__name__}' is prohibited; only read-only SELECT queries are allowed.",
            code="PROHIBITED_STATEMENT",
        )

    # Global AST security walk (covers CTEs, subqueries, expressions, and tables)
    for node in ast.walk():
        if _PROHIBITED_AST_CLASSES and isinstance(node, _PROHIBITED_AST_CLASSES):
            raise SQLValidationError(
                f"Prohibited SQL construct '{type(node).__name__}' detected.",
                code="PROHIBITED_CONSTRUCT",
            )
        if isinstance(node, exp.Func) and not isinstance(node, (exp.And, exp.Or)):
            fname = node.sql_name().lower()
            if fname not in _ALLOWED_FUNC_NAMES and not (_ALLOWED_FUNC_CLASSES and isinstance(node, _ALLOWED_FUNC_CLASSES)):
                raise SQLValidationError(
                    f"SQL function '{node.sql_name()}' is not in the approved function allowlist.",
                    code="UNAUTHORIZED_FUNCTION",
                )
        if isinstance(node, exp.Parameter):
            raise SQLValidationError(
                "Named parameters ($name) are unsupported; use positional '?' placeholders.",
                code="UNSUPPORTED_PARAM_STYLE",
            )

    placeholders = list(ast.find_all(exp.Placeholder))
    if len(placeholders) != len(clean_params):
        raise SQLValidationError(
            f"Parameter count mismatch: SQL has {len(placeholders)} '?' placeholder(s), got {len(clean_params)} parameter(s).",
            code="PARAM_COUNT_MISMATCH",
        )

    referenced_tables, is_agg, has_group_by = _validate_select_tree(
        ast,
        normalized_schema,
        allow_select_star=allow_select_star,
        require_bound_filters=require_bound_filters,
    )

    # Enforce row limit on outer query
    existing_limit = ast.args.get("limit")
    effective_limit = bounded_max
    if isinstance(existing_limit, exp.Limit) and isinstance(existing_limit.expression, exp.Literal):
        try:
            requested = int(existing_limit.expression.this)
            if requested <= 0:
                raise SQLValidationError("LIMIT must be a positive integer.", code="INVALID_LIMIT")
            effective_limit = min(requested, bounded_max)
        except ValueError as exc:
            raise SQLValidationError("LIMIT must be an integer literal.", code="INVALID_LIMIT") from exc
    elif existing_limit is not None:
        raise SQLValidationError("Dynamic or non-literal LIMIT expressions are prohibited.", code="INVALID_LIMIT")

    ast.set("limit", exp.Limit(expression=exp.Literal.number(effective_limit)))
    normalized_sql = ast.sql(dialect="duckdb")

    return ValidatedSQL(
        original_sql=sql,
        normalized_sql=normalized_sql,
        params=clean_params,
        referenced_tables=sorted(referenced_tables),
        is_aggregate=is_agg,
        effective_limit=effective_limit,
        has_group_by=has_group_by,
    )
