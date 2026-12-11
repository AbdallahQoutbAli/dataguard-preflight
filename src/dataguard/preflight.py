"""Make a reproducible preflight decision without opening a database connection."""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from .lineage import Snapshot, digest
from .tsql import UnsupportedSQL, parse_change

RESULT_VERSION = 1
POLICY_VERSION = "1"
DEFAULT_MAX_AGE_HOURS = 24


def preflight(
    sql: str,
    snapshot: Snapshot,
    database: str,
    *,
    now: datetime | None = None,
    max_age_hours: int = DEFAULT_MAX_AGE_HOURS,
) -> dict[str, Any]:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    if not 1 <= max_age_hours <= 720:
        raise ValueError("Maximum snapshot age must be between 1 and 720 hours")
    result = {
        "version": RESULT_VERSION,
        "policy_version": POLICY_VERSION,
        "evaluated_at": now.isoformat(),
        "max_snapshot_age_hours": max_age_hours,
        "database": database,
        "sql_sha256": digest(sql),
        "snapshot": {
            "sha256": snapshot.sha256,
            "source": snapshot.source,
            "captured_at": snapshot.captured_at.isoformat(),
        },
        "change": None,
        "lineage": None,
    }

    def decide(status: str, code: str, reason: str) -> dict[str, Any]:
        return {**result, "decision": status, "code": code, "reason": reason}

    try:
        change = parse_change(sql)
    except UnsupportedSQL as error:
        return decide("REVIEW", "unsupported_sql", str(error))
    result["change"] = asdict(change)

    if database != snapshot.database:
        return decide("REVIEW", "database_mismatch", "The snapshot is for a different database")
    if snapshot.identifier_matching != "binary":
        return decide("REVIEW", "unknown_identifier_matching", "Exact identifier matching has not been verified")
    age = now - snapshot.captured_at
    if age < -timedelta(minutes=5):
        return decide("REVIEW", "future_snapshot", "The snapshot timestamp is in the future")
    if age > timedelta(hours=max_age_hours):
        return decide("REVIEW", "stale_snapshot", "The snapshot is too old for a preflight decision")

    table = snapshot.tables.get((change.schema, change.table))
    if table is None:
        return decide("REVIEW", "unknown_table", "The table was not resolved in the snapshot")
    column_node = table.columns.get(change.column)

    if change.operation == "add":
        result["lineage"] = trace = snapshot.trace(table.node)
        if column_node is not None:
            return decide("FAIL", "column_already_exists", "The column already exists in the snapshot")
        if change.nullable is not True:
            return decide("REVIEW", "addition_requires_review", "Only explicitly nullable additions qualify for PASS")
        if not table.column_inventory_complete or not table.explicit_projections_verified or trace["coverage_gap_count"]:
            return decide("REVIEW", "incomplete_addition_coverage", "Column inventory or downstream projections are unverified")
        return decide("PASS", "verified_nullable_addition", "The snapshot verifies column inventory and explicit downstream projections")

    if column_node is None:
        return decide("REVIEW", "unknown_column", "The column was not resolved in the snapshot")
    result["lineage"] = trace = snapshot.trace(column_node)
    if change.operation == "drop" and trace["impacted_count"]:
        return decide("FAIL", "known_downstream_dependencies", "The column has recorded downstream dependencies")
    if trace["coverage_gap_count"] or snapshot.nodes[table.node].coverage != "complete" or not table.column_inventory_complete:
        return decide("REVIEW", "incomplete_column_coverage", "Downstream coverage or column inventory is incomplete")
    return decide("REVIEW", "destructive_or_type_change", "A reviewer must assess compatibility and operational impact")
