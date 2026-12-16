"""Rewrite the original Oracle scripts so PostgreSQL can load them.

    python -m data.synthetic.oracle_to_pg northwind       # print converted SQL

Only dialect is changed here; fixing and re-theming the data happens in
retheme.py and transform.sql.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

SOURCES = Path(__file__).resolve().parent.parent / "sources"
SCHEMAS = {"northwind": "ext_northwind"}

_SESSION = re.compile(r"^\s*(ALTER SESSION\b.*|SET DEFINE OFF|COMMIT)\s*;\s*$", re.I | re.M)


def convert_ddl(sql: str) -> str:
    sql = re.sub(r"\bvarchar2\s*\(\s*(\d+)(?:\s+(?:byte|char))?\s*\)", r"varchar(\1)", sql, flags=re.I)
    sql = re.sub(r"\bnumber(\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?(?=\s*[,\n)]|\s+not\b)",
                 lambda m: "numeric" + (m[1] or ""), sql, flags=re.I)
    return sql


def convert_data(sql: str) -> str:
    sql = _SESSION.sub("", sql)
    sql = sql.replace("'DD/MM/RRRR'", "'DD/MM/YYYY'")
    # Turkish decimal comma in a quoted number: '2100,45' -> '2100.45'
    return re.sub(r"'(\d+),(\d+)'", r"'\1.\2'", sql)


def convert(source: str) -> str:
    schema = SCHEMAS[source]
    ddl = (SOURCES / source / "01_create.sql").read_text(encoding="utf-8-sig")
    data = (SOURCES / source / "02_data.sql").read_text(encoding="utf-8-sig")
    return (f"create schema {schema};\nset search_path = {schema};\n"
            f"{convert_ddl(ddl)}\n{convert_data(data)}\nreset search_path;\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(convert(sys.argv[1]))
