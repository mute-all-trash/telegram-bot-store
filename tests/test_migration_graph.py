import ast
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


def test_alembic_migrations_have_one_head() -> None:
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    assert script.get_heads() == ["0009_inventory_movement_ledger"]


def test_checkout_migration_replaces_both_payment_status_constraints() -> None:
    migration_path = Path("migrations/versions/0008_payment_checkout_lock.py")
    tree = ast.parse(migration_path.read_text(encoding="utf-8"))

    upgrade = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
    )
    downgrade = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "downgrade"
    )

    def called_constraint_names(function: ast.FunctionDef, method: str) -> set[str]:
        names = set()
        for node in ast.walk(function):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr == method and node.args and isinstance(node.args[0], ast.Constant):
                if isinstance(node.args[0].value, str):
                    names.add(node.args[0].value)
        return names

    assert called_constraint_names(upgrade, "drop_constraint") == {
        "ck_payments_valid_payment_status",
        "ck_payments_valid_status",
    }
    assert called_constraint_names(upgrade, "create_check_constraint") == {
        "ck_payments_valid_status"
    }
    assert called_constraint_names(downgrade, "create_check_constraint") == {
        "ck_payments_valid_payment_status",
        "ck_payments_valid_status",
    }


def test_inventory_ledger_migration_blocks_truncate() -> None:
    migration_path = Path("migrations/versions/0009_inventory_movement_ledger.py")
    tree = ast.parse(migration_path.read_text(encoding="utf-8"))

    upgrade = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
    )
    downgrade = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "downgrade"
    )

    upgrade_sql = [
        node.args[0].value
        for node in ast.walk(upgrade)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]
    downgrade_sql = [
        node.args[0].value
        for node in ast.walk(downgrade)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]

    assert any(
        "BEFORE TRUNCATE ON inventory_movements" in statement
        and "FOR EACH STATEMENT" in statement
        for statement in upgrade_sql
    )
    assert any(
        "trg_inventory_movements_no_truncate" in statement
        for statement in downgrade_sql
    )


def test_inventory_ledger_backfill_locks_source_tables_before_reading() -> None:
    migration_path = Path("migrations/versions/0009_inventory_movement_ledger.py")
    source = migration_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    upgrade = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade"
    )

    lock_calls = [
        node for node in ast.walk(upgrade)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and "LOCK TABLE products, inventory_reservations IN SHARE ROW EXCLUSIVE MODE"
        in node.args[0].value
    ]
    source_reads = [
        node for node in ast.walk(upgrade)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "bind"
    ]

    assert len(lock_calls) == 1
    assert source_reads
    assert lock_calls[0].lineno < min(node.lineno for node in source_reads)


def test_alembic_migrations_resolve_full_chain() -> None:
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)

    heads = script.get_heads()
    assert heads == ["0009_inventory_movement_ledger"]
    revisions = list(script.walk_revisions("base", heads[0]))
    ids = [revision.revision for revision in revisions]
    assert ids[0] == "0009_inventory_movement_ledger"
    assert ids[-1] == "0001_initial"
    assert "0003_payment_states" in ids
    assert "0003_lifecycle_constraints" in ids
    assert "0004_admin_audit_logs" in ids
    assert "0008_payment_checkout_lock" in ids
