"""Command line and CI entry point."""

import argparse
import json
import sys
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

from .lineage import load_snapshot
from .preflight import preflight
from .runtime import add_snapshot_arguments, read_snapshot
from .tsql import MAX_SQL_CHARS

EXIT_CODES = {"PASS": 0, "REVIEW": 2, "FAIL": 3}


def read_sql(path: str) -> str:
    if path == "-":
        sql = sys.stdin.read(MAX_SQL_CHARS + 1)
    else:
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            sql = stream.read(MAX_SQL_CHARS + 1)
    if len(sql) > MAX_SQL_CHARS:
        raise ValueError("SQL exceeds the size limit")
    return sql


def demo() -> int:
    payload = json.loads(files("dataguard").joinpath("demo_snapshot.json").read_text())
    now = datetime.now(UTC)
    payload["captured_at"] = now.isoformat()
    snapshot = load_snapshot(json.dumps(payload).encode())
    examples = [
        ("PASS", "ALTER TABLE sales.Orders ADD Channel varchar(30) NULL;"),
        ("FAIL", "ALTER TABLE sales.Orders DROP COLUMN NetAmount;"),
        ("REVIEW", "ALTER TABLE sales.Orders ALTER COLUMN NetAmount decimal(12,2) NULL;"),
        ("REVIEW", "ALTER TABLE sales.PendingOrders ADD Channel varchar(30) NULL;"),
    ]
    matches = True
    for expected, sql in examples:
        result = preflight(sql, snapshot, "RetailDemo", now=now)
        matches = matches and result["decision"] == expected
        paths = [
            " -> ".join([asset["path"][0]["from"], *(edge["to"] for edge in asset["path"])])
            for asset in (result["lineage"] or {}).get("impacted", [])
            if asset["kind"] == "report"
        ]
        print(json.dumps({
            "sql": sql, "expected": expected, "decision": result["decision"],
            "reason": result["reason"], "report_paths": paths,
        }))
    return 0 if matches else 3


def main() -> int:
    parser = argparse.ArgumentParser(prog="dataguard")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="Review one proposed change and emit JSON")
    add_snapshot_arguments(check)
    check.add_argument("sql_file", help="SQL file, or - to read standard input")
    validate = commands.add_parser("validate-snapshot", help="Validate the snapshot schema and references")
    validate.add_argument("snapshot", type=Path)
    commands.add_parser("demo", help="Run synthetic PASS, FAIL and REVIEW examples")
    args = parser.parse_args()

    try:
        if args.command == "demo":
            return demo()
        snapshot = read_snapshot(args.snapshot)
        if args.command == "validate-snapshot":
            print(json.dumps({"database": snapshot.database, "sha256": snapshot.sha256, "tables": len(snapshot.tables)}))
            return 0
        result = preflight(read_sql(args.sql_file), snapshot, args.database, max_age_hours=args.max_age_hours)
    except (OSError, ValueError) as error:
        print(f"dataguard: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return EXIT_CODES[result["decision"]]


if __name__ == "__main__":
    raise SystemExit(main())
