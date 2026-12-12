"""Widen internal chunk tables without retaining SQLite's numeric affinity."""
from __future__ import annotations

import re
import sqlite3
from uuid import uuid4


def _quote(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _numeric_affinity(declaration: str) -> bool:
    declared = str(declaration or "").upper()
    if "INT" in declared:
        return True
    if any(token in declared for token in ("CHAR", "CLOB", "TEXT")):
        return False
    return bool(declared and "BLOB" not in declared)


def widen_text_columns(
    connection: sqlite3.Connection, table_name: str, columns: dict[str, str],
) -> None:
    """Preserve rows and schema metadata while widening supported cache columns.

    The application creates ordinary unconstrained chunk tables. Refuse custom
    constraints rather than silently discarding them during a schema change.
    The caller's transaction includes the subsequent chunk insertion.
    """
    information = connection.execute(f"PRAGMA table_xinfo({_quote(table_name)})").fetchall()
    promoted = {str(row[1]): columns[str(row[1])] for row in information
                if str(row[1]) in columns and _numeric_affinity(str(row[2]))}
    if not promoted:
        return
    schema_row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table_name,),
    ).fetchone()
    schema = str(schema_row[0] if schema_row else "")
    # Quoted business column names can themselves contain words such as CHECK.
    bare_schema = re.sub(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'|`(?:[^`]|``)*`|\[[^\]]*\]', "", schema)
    objects = connection.execute(
        "SELECT type, sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index', 'trigger')",
        (table_name,),
    ).fetchall()
    constrained = any(row[3] or row[4] is not None or row[5] or row[6] for row in information)
    constrained = constrained or bool(re.search(
        r"\b(?:CHECK|UNIQUE|PRIMARY|REFERENCES|GENERATED|COLLATE|STRICT|WITHOUT)\b", bare_schema, re.IGNORECASE,
    ))
    constrained = constrained or any(kind == "index" and sql is None for kind, sql in objects)
    constrained = constrained or bool(connection.execute(f"PRAGMA foreign_key_list({_quote(table_name)})").fetchall())
    tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    constrained = constrained or any(
        str(foreign[2]).casefold() == str(table_name).casefold()
        for (other,) in tables if str(other) != table_name
        for foreign in connection.execute(f"PRAGMA foreign_key_list({_quote(str(other))})").fetchall()
    )
    names = [str(row[1]) for row in information]
    used = {name.casefold() for name in names}
    row_identifier = next((name for name in ("rowid", "_rowid_", "oid") if name not in used), None)
    if constrained or row_identifier is None:
        raise ValueError(
            "Gemischte Spalten können in dieser Tabelle nicht sicher erweitert werden: "
            "Benutzerdefinierte Tabellenbedingungen oder Zeilenkennungen sind vorhanden"
        )

    if not connection.in_transaction:
        connection.execute("BEGIN")
    temporary = "__rf_widen_" + uuid4().hex
    definitions = ", ".join(
        f"{_quote(str(row[1]))} {'TEXT' if str(row[1]) in promoted else str(row[2] or '')}".rstrip()
        for row in information
    )
    connection.execute(f"CREATE TABLE {_quote(temporary)} ({definitions})")
    selected = []
    converter = "__rf_text_" + uuid4().hex
    # Python str gives a consistent full round-trip float representation
    # across SQLite versions, including versions with shorter CAST output.
    def text_value(value, boolean):
        if value is None:
            return None
        if boolean:
            truth = bool(int(value)) if isinstance(value, (int, float)) else str(value).strip().casefold() in {
                "1", "true", "wahr", "yes", "ja",
            }
            return str(truth)
        return str(value)

    connection.create_function(converter, 2, text_value)
    for name in names:
        value = _quote(name)
        if name in promoted:
            value = f"{_quote(converter)}({value}, {int(promoted[name] == 'boolean')})"
        selected.append(value)
    identifier = _quote(row_identifier)
    target_columns = ", ".join([identifier, *(_quote(name) for name in names)])
    source_columns = ", ".join([identifier, *selected])
    try:
        connection.execute(
            f"INSERT INTO {_quote(temporary)} ({target_columns}) "
            f"SELECT {source_columns} FROM {_quote(table_name)} ORDER BY {identifier}"
        )
    finally:
        connection.create_function(converter, 2, None)
    connection.execute(f"DROP TABLE {_quote(table_name)}")
    connection.execute(f"ALTER TABLE {_quote(temporary)} RENAME TO {_quote(table_name)}")
    for _kind, sql in objects:
        if sql:
            connection.execute(str(sql))
