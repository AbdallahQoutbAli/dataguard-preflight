"""Validate lineage snapshots and trace known downstream dependencies."""

import json
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

MAX_SNAPSHOT_BYTES = 4_000_000
MAX_RESULTS = 50
MAX_PATH_EDGES = 64
SCHEMA = json.loads(files("dataguard").joinpath("snapshot.schema.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


class SnapshotError(ValueError):
    """The lineage snapshot could not be validated."""


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def unique_properties(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for name, value in pairs:
        if name in result:
            raise SnapshotError("Duplicate JSON property")
        result[name] = value
    return result


@dataclass(frozen=True)
class Node:
    id: str
    label: str
    kind: str
    coverage: str


@dataclass(frozen=True)
class Table:
    node: str
    column_inventory_complete: bool
    explicit_projections_verified: bool
    columns: dict[str, str]


@dataclass(frozen=True)
class Snapshot:
    source: str
    captured_at: datetime
    sha256: str
    database: str
    identifier_matching: str
    nodes: dict[str, Node]
    downstream: dict[str, tuple[tuple[str, str], ...]]
    tables: dict[tuple[str, str], Table]

    def trace(self, origin: str) -> dict[str, Any]:
        parents: dict[str, tuple[str, str] | None] = {origin: None}
        queue = deque([origin])
        gaps = []
        while queue:
            current = queue.popleft()
            if self.nodes[current].coverage != "complete":
                gaps.append(current)
            for target, evidence in self.downstream.get(current, ()):
                if target not in parents:
                    parents[target] = (current, evidence)
                    queue.append(target)
        impacted = sorted(
            (node_id for node_id in parents if node_id != origin),
            key=lambda node_id: (self.nodes[node_id].kind, self.nodes[node_id].label, node_id),
        )
        paths = []
        for node_id in impacted[:MAX_RESULTS]:
            steps = []
            current = node_id
            while (link := parents[current]) is not None and len(steps) < MAX_PATH_EDGES:
                previous, evidence = link
                steps.append({"from": previous, "to": current, "evidence": evidence})
                current = previous
            node = self.nodes[node_id]
            paths.append({
                "id": node.id, "label": node.label, "kind": node.kind,
                "path": list(reversed(steps)), "path_truncated": current != origin,
            })
        return {
            "origin": origin,
            "impacted_count": len(impacted),
            "impacted": paths,
            "coverage_gap_count": len(gaps),
            "coverage_gaps": sorted(gaps)[:MAX_RESULTS],
        }


def require_node(nodes: dict[str, Node], node_id: str, kind: str | None = None) -> None:
    if node_id not in nodes or (kind is not None and nodes[node_id].kind != kind):
        raise SnapshotError("A table, column or edge references a missing or incompatible node")


def load_snapshot(raw: bytes) -> Snapshot:
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise SnapshotError("Snapshot exceeds the size limit")
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_properties)
    except (UnicodeError, ValueError, RecursionError) as error:
        if isinstance(error, SnapshotError):
            raise
        raise SnapshotError("Snapshot must be valid UTF-8 JSON") from error

    problem = next(VALIDATOR.iter_errors(payload), None)
    if problem:
        raise SnapshotError(f"Invalid snapshot at {problem.json_path} ({problem.validator})")
    try:
        captured_at = datetime.fromisoformat(payload["captured_at"].replace("Z", "+00:00"))
        if captured_at.utcoffset() is None:
            raise ValueError("Missing offset")
    except ValueError as error:
        raise SnapshotError("Snapshot timestamp must include a UTC offset") from error

    nodes = {}
    for item in payload["nodes"]:
        node = Node(**item)
        if node.id in nodes:
            raise SnapshotError("Duplicate node ID")
        nodes[node.id] = node

    adjacency: dict[str, dict[str, str]] = {}
    for item in payload["edges"]:
        upstream, downstream = item["from"], item["to"]
        require_node(nodes, upstream)
        require_node(nodes, downstream)
        neighbors = adjacency.setdefault(upstream, {})
        if downstream in neighbors or upstream == downstream:
            raise SnapshotError("Duplicate edge or self-reference")
        neighbors[downstream] = item["evidence"]

    tables = {}
    registered_nodes: set[str] = set()
    for item in payload["tables"]:
        key = (item["schema"], item["table"])
        table = Table(
            item["node"], item["column_inventory_complete"],
            item["explicit_projections_verified"], item["columns"],
        )
        require_node(nodes, table.node, "table")
        for node_id in table.columns.values():
            require_node(nodes, node_id, "column")
        table_nodes = [table.node, *table.columns.values()]
        if key in tables or len(set(table_nodes)) != len(table_nodes) or registered_nodes.intersection(table_nodes):
            raise SnapshotError("Duplicate table or reused SQL object node")
        registered_nodes.update(table_nodes)
        tables[key] = table

    return Snapshot(
        payload["source"], captured_at, sha256(raw).hexdigest(), payload["database"],
        payload["identifier_matching"], nodes,
        {key: tuple(sorted(value.items())) for key, value in adjacency.items()}, tables,
    )
