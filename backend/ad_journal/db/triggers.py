"""Database triggers, generated from the model's own column list.

The trigger bodies are built from `SEALED_COLUMNS` rather than written
out by hand. A hand-written trigger and a hand-written guard drift the
first time a column is added: the column appears in the model, someone
remembers the ORM listener, and the trigger keeps protecting the set it
knew about a year ago. Generating both from one tuple removes that
possibility, and a test asserts every column on the table is accounted
for in one list or the other.

SQLite and Postgres get equivalent triggers, so that development and
production fail the same way. A guarantee that holds only in production
is one nobody has ever seen work.
"""

from __future__ import annotations

from ad_journal.db.models import SEALED_COLUMNS
from ad_journal.db.seal import TRIGGER_MESSAGE, TRIGGER_SQLSTATE

SQLITE_TRIGGER_NAME = "trg_intents_sealed_immutable"
SQLITE_DELETE_TRIGGER_NAME = "trg_intents_sealed_no_delete"
POSTGRES_FUNCTION_NAME = "intents_reject_sealed_mutation"
POSTGRES_TRIGGER_NAME = "trg_intents_sealed_immutable"
POSTGRES_DELETE_TRIGGER_NAME = "trg_intents_sealed_no_delete"


def _sqlite_change_predicate() -> str:
    """`IS NOT` in SQLite compares NULLs correctly, unlike `<>`.

    `NEW.strike <> OLD.strike` is NULL when either side is NULL, and a
    NULL predicate is not true, so a column changing from a value to
    NULL would pass straight through the guard.
    """
    return "\n     OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in SEALED_COLUMNS)


def sqlite_create() -> list[str]:
    return [
        f"""
        CREATE TRIGGER {SQLITE_TRIGGER_NAME}
        BEFORE UPDATE ON intents
        FOR EACH ROW
        WHEN OLD.sealed_at IS NOT NULL
         AND ({_sqlite_change_predicate()})
        BEGIN
            SELECT RAISE(ABORT, '{TRIGGER_MESSAGE}');
        END;
        """,
        f"""
        CREATE TRIGGER {SQLITE_DELETE_TRIGGER_NAME}
        BEFORE DELETE ON intents
        FOR EACH ROW
        WHEN OLD.sealed_at IS NOT NULL
        BEGIN
            SELECT RAISE(ABORT, '{TRIGGER_MESSAGE}');
        END;
        """,
    ]


def sqlite_drop() -> list[str]:
    return [
        f"DROP TRIGGER IF EXISTS {SQLITE_DELETE_TRIGGER_NAME};",
        f"DROP TRIGGER IF EXISTS {SQLITE_TRIGGER_NAME};",
    ]


def _postgres_change_predicate() -> str:
    # `IS DISTINCT FROM` is the Postgres spelling of a NULL-safe
    # comparison, for the same reason SQLite needs `IS NOT`.
    return "\n       OR ".join(
        f"NEW.{column} IS DISTINCT FROM OLD.{column}" for column in SEALED_COLUMNS
    )


def postgres_create() -> list[str]:
    return [
        f"""
        CREATE OR REPLACE FUNCTION {POSTGRES_FUNCTION_NAME}()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.sealed_at IS NOT NULL THEN
                    RAISE EXCEPTION '{TRIGGER_MESSAGE}'
                        USING ERRCODE = '{TRIGGER_SQLSTATE}',
                              CONSTRAINT = '{TRIGGER_MESSAGE}';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.sealed_at IS NOT NULL AND (
               {_postgres_change_predicate()}
            ) THEN
                RAISE EXCEPTION '{TRIGGER_MESSAGE}'
                    USING ERRCODE = '{TRIGGER_SQLSTATE}',
                          CONSTRAINT = '{TRIGGER_MESSAGE}';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """,
        f"""
        CREATE TRIGGER {POSTGRES_TRIGGER_NAME}
        BEFORE UPDATE ON intents
        FOR EACH ROW EXECUTE FUNCTION {POSTGRES_FUNCTION_NAME}();
        """,
        f"""
        CREATE TRIGGER {POSTGRES_DELETE_TRIGGER_NAME}
        BEFORE DELETE ON intents
        FOR EACH ROW EXECUTE FUNCTION {POSTGRES_FUNCTION_NAME}();
        """,
    ]


def postgres_drop() -> list[str]:
    return [
        f"DROP TRIGGER IF EXISTS {POSTGRES_DELETE_TRIGGER_NAME} ON intents;",
        f"DROP TRIGGER IF EXISTS {POSTGRES_TRIGGER_NAME} ON intents;",
        f"DROP FUNCTION IF EXISTS {POSTGRES_FUNCTION_NAME}();",
    ]


def create_statements(dialect_name: str) -> list[str]:
    if dialect_name == "sqlite":
        return sqlite_create()
    if dialect_name == "postgresql":
        return postgres_create()
    raise RuntimeError(
        f"No seal trigger is defined for the {dialect_name!r} dialect. "
        "Refusing to create a schema whose sealed intents are protected by "
        "application code alone."
    )


def drop_statements(dialect_name: str) -> list[str]:
    if dialect_name == "sqlite":
        return sqlite_drop()
    if dialect_name == "postgresql":
        return postgres_drop()
    return []
