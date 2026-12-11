import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from dataguard.api import create_app
from dataguard.runtime import Configuration
from test_preflight import ADD, DROP, fixture


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.snapshot = Path(directory.name) / "snapshot.json"
        self.snapshot.write_text(json.dumps(fixture(datetime.now(UTC))), encoding="utf-8")
        self.configuration = Configuration(self.snapshot, "RetailDemo", 24)

    def test_http_actual_request(self):
        from fastapi.testclient import TestClient

        client = TestClient(create_app(self.configuration))
        request = {"headers": {"content-type": "text/plain"}, "content": DROP}
        result = client.post("/v1/preflight", **request)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["decision"], "FAIL")
        self.assertEqual(client.post("/v1/preflight", json={"sql": DROP}).status_code, 415)
        self.assertEqual(client.post("/v1/preflight", headers=request["headers"], content="a" * 17000).status_code, 413)
        self.snapshot.write_text("{}", encoding="utf-8")
        self.assertEqual(client.post("/v1/preflight", **request).status_code, 503)

    def test_mcp_stdio_round_trip(self):
        import anyio
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        parameters = StdioServerParameters(
            command=sys.executable,
            args=[
                "-c", "from dataguard.mcp_server import main; main()",
                "--database", "RetailDemo", "--snapshot", str(self.snapshot),
            ],
        )

        async def call_tool():
            with anyio.fail_after(15):
                async with stdio_client(parameters) as (reader, writer):
                    async with ClientSession(reader, writer) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        self.assertEqual([tool.name for tool in tools.tools], ["review_sql_change"])
                        response = await session.call_tool("review_sql_change", {"sql": ADD})
                        self.assertFalse(response.isError, response.content)
                        self.assertEqual(response.structuredContent["decision"], "PASS")

        anyio.run(call_tool)
