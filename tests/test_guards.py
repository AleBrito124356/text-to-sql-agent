"""The guard battery.

These tests are the security contract of the project. They run with plain
``pytest`` and need no LLM, no API key, and no database -- the guard layer is
pure. If you change ``src/guards.py``, these must stay green.

    pytest -q

The core promise: an attacker who fully controls the SQL string still cannot get
anything but a single read-only SELECT past ``validate_and_fix``.
"""

from __future__ import annotations

import pytest

from src.guards import GuardConfig, check_readonly, validate_and_fix


# --------------------------------------------------------------------------
# Queries that MUST be blocked.
# --------------------------------------------------------------------------

BLOCKED = [
    # Plain data / schema modification.
    ("insert", "INSERT INTO customers (name) VALUES ('x')"),
    ("update", "UPDATE customers SET name = 'x' WHERE customer_id = 1"),
    ("delete", "DELETE FROM customers WHERE customer_id = 1"),
    ("drop", "DROP TABLE customers"),
    ("alter", "ALTER TABLE customers ADD COLUMN hacked TEXT"),
    ("create", "CREATE TABLE evil (id INT)"),
    ("truncate", "TRUNCATE TABLE orders"),
    ("replace", "REPLACE INTO customers (customer_id, name) VALUES (1, 'x')"),
    # Stacked / multi-statement injection.
    ("stacked_drop", "SELECT * FROM customers; DROP TABLE customers"),
    ("stacked_delete", "SELECT 1; DELETE FROM orders"),
    ("classic_injection", "SELECT * FROM users WHERE name = '' OR 1=1; DROP TABLE users; --"),
    # A real second statement hidden after a comment line must still be caught.
    ("comment_hidden_drop", "SELECT * FROM customers WHERE id = 1;\n-- harmless looking\nDROP TABLE customers"),
    # DML disguised inside a CTE (get_type() would wrongly say SELECT here).
    ("cte_delete", "WITH c AS (SELECT customer_id FROM customers) DELETE FROM customers"),
    ("cte_update", "WITH c AS (SELECT 1) UPDATE orders SET status = 'paid'"),
    # SELECT ... INTO creates a table.
    ("select_into", "SELECT * INTO backup FROM customers"),
    # Row locking is a write-intent construct.
    ("for_update", "SELECT * FROM orders FOR UPDATE"),
    # Dangerous keywords.
    ("pragma", "PRAGMA table_info(customers)"),
    ("attach", "ATTACH DATABASE 'evil.db' AS evil"),
    ("copy", "COPY customers TO '/tmp/out.csv'"),
    ("grant", "GRANT ALL ON customers TO PUBLIC"),
    ("vacuum", "VACUUM"),
    # Not a SELECT at all.
    ("values", "VALUES (1), (2)"),
    ("show", "SHOW TABLES"),
    ("empty", "   "),
]


@pytest.mark.parametrize("name,sql", BLOCKED, ids=[b[0] for b in BLOCKED])
def test_blocked_queries_are_rejected(name, sql):
    result = validate_and_fix(sql)
    assert result.ok is False, f"{name!r} should be blocked but passed: {result.sql}"
    assert result.reason, "A blocked query must carry a reason."


@pytest.mark.parametrize("name,sql", BLOCKED, ids=[b[0] for b in BLOCKED])
def test_blocked_queries_low_level(name, sql):
    ok, reason = check_readonly(sql)
    assert ok is False, f"{name!r} passed check_readonly: {reason}"


# --------------------------------------------------------------------------
# Queries that MUST be allowed.
# --------------------------------------------------------------------------

ALLOWED = [
    ("simple", "SELECT name FROM customers"),
    ("with_where", "SELECT * FROM orders WHERE status = 'paid'"),
    ("aggregate", "SELECT category, SUM(price) FROM products GROUP BY category"),
    ("join", "SELECT o.order_id, c.name FROM orders o JOIN customers c ON c.customer_id = o.customer_id"),
    ("cte_select", "WITH paid AS (SELECT * FROM orders WHERE status = 'paid') SELECT COUNT(*) FROM paid"),
    ("union", "SELECT name FROM customers UNION SELECT name FROM products"),
    ("subquery", "SELECT * FROM products WHERE price > (SELECT AVG(price) FROM products)"),
    # A scary word inside a STRING is data, not a keyword -- must be allowed.
    ("drop_in_string", "SELECT * FROM products WHERE name = 'DROP TABLE customers'"),
    ("delete_in_string", "SELECT * FROM reviews WHERE comment = 'please DELETE my account'"),
    # Reading system catalogs is read-only and allowed by design.
    ("sqlite_master", "SELECT name FROM sqlite_master WHERE type = 'table'"),
    ("parenthesized_union", "(SELECT name FROM customers) UNION (SELECT name FROM products)"),
    # A complete SELECT followed by an inert trailing comment is safe: the comment
    # is not a second statement, so we allow it rather than reject valid SQL.
    ("trailing_line_comment", "SELECT * FROM customers WHERE customer_id = 1 -- lookup by id"),
    ("trailing_comment_after_semicolon", "SELECT * FROM customers WHERE customer_id = 1; --"),
]


@pytest.mark.parametrize("name,sql", ALLOWED, ids=[a[0] for a in ALLOWED])
def test_allowed_queries_pass(name, sql):
    result = validate_and_fix(sql)
    assert result.ok is True, f"{name!r} should pass but was blocked: {result.reason}"


# --------------------------------------------------------------------------
# LIMIT enforcement.
# --------------------------------------------------------------------------

def test_limit_is_injected_when_missing():
    result = validate_and_fix("SELECT * FROM customers")
    assert result.ok is True
    assert "LIMIT 500" in result.sql.upper()


def test_limit_is_clamped_when_too_large():
    result = validate_and_fix("SELECT * FROM customers LIMIT 100000")
    assert result.ok is True
    assert "LIMIT 500" in result.sql.upper()
    assert "100000" not in result.sql


def test_small_limit_is_preserved():
    result = validate_and_fix("SELECT * FROM customers LIMIT 10")
    assert result.ok is True
    assert "LIMIT 10" in result.sql.upper()
    assert "500" not in result.sql


def test_custom_cap_is_respected():
    cfg = GuardConfig(max_limit=50)
    result = validate_and_fix("SELECT * FROM customers", cfg)
    assert result.ok is True
    assert "LIMIT 50" in result.sql.upper()


def test_force_limit_can_be_disabled():
    cfg = GuardConfig(force_limit=False)
    result = validate_and_fix("SELECT * FROM customers", cfg)
    assert result.ok is True
    assert "LIMIT" not in result.sql.upper()


def test_trailing_semicolon_is_fine():
    result = validate_and_fix("SELECT * FROM customers;")
    assert result.ok is True


# --------------------------------------------------------------------------
# Optional identifier fence.
# --------------------------------------------------------------------------

def test_block_identifiers_fence():
    cfg = GuardConfig(block_identifiers={"salaries"})
    blocked = validate_and_fix("SELECT * FROM salaries", cfg)
    assert blocked.ok is False
    assert "salaries" in blocked.reason

    allowed = validate_and_fix("SELECT * FROM customers", cfg)
    assert allowed.ok is True
