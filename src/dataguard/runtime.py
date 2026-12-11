"""Shared configuration for the local API and MCP entry points."""

import argparse
from dataclasses import dataclass
from pathlib import Path

from .lineage import MAX_SNAPSHOT_BYTES, Snapshot, SnapshotError, load_snapshot
from .preflight import DEFAULT_MAX_AGE_HOURS, preflight


def read_snapshot(path: Path) -> Snapshot:
    with path.open("rb") as stream:
        return load_snapshot(stream.read(MAX_SNAPSHOT_BYTES + 1))


def valid_max_age(value: str) -> int:
    try:
        hours = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Expected a whole number of hours") from error
    if not 1 <= hours <= 720:
        raise argparse.ArgumentTypeError("Expected 1 to 720 hours")
    return hours


def add_snapshot_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--database", required=True, help="Exact database name from trusted configuration")
    parser.add_argument("--max-age-hours", type=valid_max_age, default=DEFAULT_MAX_AGE_HOURS)


@dataclass(frozen=True)
class Configuration:
    snapshot_path: Path
    database: str
    max_age_hours: int

    def check(self, sql: str) -> dict:
        try:
            snapshot = read_snapshot(self.snapshot_path)
        except (OSError, SnapshotError) as error:
            raise SnapshotError("Configured snapshot is unavailable or invalid") from error
        return preflight(sql, snapshot, self.database, max_age_hours=self.max_age_hours)
