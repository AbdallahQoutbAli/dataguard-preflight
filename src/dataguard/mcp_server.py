"""Local MCP tool for reviewing a proposed change."""

import argparse
from typing import Any

from .runtime import Configuration, add_snapshot_arguments
from .tsql import MAX_SQL_CHARS


def create_server(configuration: Configuration):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    server = FastMCP("DataGuard Preflight")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def review_sql_change(sql: str) -> dict[str, Any]:
        """Review one proposed T-SQL change using the configured snapshot. Return policy evidence."""
        if len(sql) > MAX_SQL_CHARS:
            raise ValueError("SQL exceeds the size limit")
        return configuration.check(sql)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(prog="dataguard-mcp")
    add_snapshot_arguments(parser)
    args = parser.parse_args()
    try:
        server = create_server(Configuration(args.snapshot, args.database, args.max_age_hours))
    except ImportError:
        parser.exit(1, "Install the MCP extra with pip install 'dataguard-preflight[mcp]'\n")
    server.run(transport="stdio")
