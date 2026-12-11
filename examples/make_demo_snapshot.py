"""Write a fresh synthetic snapshot for local CLI, API and MCP examples."""

import json
from datetime import UTC, datetime
from importlib.resources import files


if __name__ == "__main__":
    fixture = files("dataguard").joinpath("demo_snapshot.json")
    snapshot = json.loads(fixture.read_text(encoding="utf-8"))
    snapshot["captured_at"] = datetime.now(UTC).isoformat()
    print(json.dumps(snapshot, indent=2))
