import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path

from dataguard.lineage import SnapshotError, load_snapshot
from dataguard.preflight import preflight
from dataguard.tsql import UnsupportedSQL, parse_change

ADD = "ALTER TABLE sales.Orders ADD Channel varchar(30) NULL;"
DROP = "ALTER TABLE sales.Orders DROP COLUMN NetAmount;"
ALTER = "ALTER TABLE sales.Orders ALTER COLUMN NetAmount decimal(12,2) NULL;"
NOW = datetime(2026, 12, 10, tzinfo=UTC)


def fixture(now=NOW):
    payload = json.loads(files("dataguard").joinpath("demo_snapshot.json").read_text())
    payload["captured_at"] = now.isoformat()
    return payload


def snapshot(payload):
    return load_snapshot(json.dumps(payload).encode())


class ParserTests(unittest.TestCase):
    def test_sql_server_add_with_comments_and_quoted_identifiers(self):
        change = parse_change(
            "/* proposed */ alter TABLE [Sales Ops].[Order]]Book] ADD [Order Channel] "
            "nvarchar(MAX) NULL; -- reviewer comment"
        )
        self.assertEqual((change.schema, change.table, change.column), ("Sales Ops", "Order]Book", "Order Channel"))
        self.assertEqual(change.data_type, "nvarchar(max)")
        self.assertTrue(change.nullable)

    def test_supported_type_forms(self):
        self.assertEqual(parse_change(ALTER).data_type, "decimal(12,2)")
        self.assertEqual(parse_change(ALTER.replace("decimal(12,2)", "datetime2(7)")).data_type, "datetime2(7)")
        self.assertFalse(parse_change(ADD.replace(" NULL;", " NOT NULL;")).nullable)

    def test_unsupported_constructs_fail_closed(self):
        invalid = [
            "", "SELECT 1", "ALTER TABLE Orders ADD Channel int NULL",
            "ALTER TABLE Warehouse.sales.Orders ADD Channel int NULL",
            "ALTER TABLE sales.Orders ADD COLUMN Channel int NULL",
            "ALTER TABLE sales.Orders ADD Channel int NULL DEFAULT 0",
            "ALTER TABLE sales.Orders DROP COLUMN NetAmount, TaxAmount",
            "ALTER TABLE sales.Orders ADD Channel varchar(9000) NULL",
            "ALTER TABLE sales.Orders ADD Channel decimal(4,5) NULL",
            "ALTER TABLE sales.Orders ADD Channel nvarchar(4001) NULL",
            ADD + "\nGO",
            ADD + " SELECT 1",
            ADD + "/* unterminated",
            ADD + "/* outer /* nested */ end */",
        ]
        for sql in invalid:
            with self.subTest(sql=sql), self.assertRaises(UnsupportedSQL):
                parse_change(sql)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.payload = fixture()

    def check(self, sql, database="RetailDemo"):
        return preflight(sql, snapshot(self.payload), database, now=NOW)

    def test_pass_for_verified_nullable_addition(self):
        result = self.check(ADD)
        self.assertEqual(result["decision"], "PASS")
        self.assertEqual(len(result["sql_sha256"]), 64)
        self.assertNotIn(ADD, json.dumps(result))

    def test_drop_lists_downstream_path(self):
        result = self.check(DROP)
        self.assertEqual(result["decision"], "FAIL")
        self.assertEqual(result["lineage"]["impacted_count"], 3)
        path = next(asset["path"] for asset in result["lineage"]["impacted"] if asset["kind"] == "report")
        self.assertEqual([step["to"] for step in path], ["sales_view", "sales_model", "revenue_report"])
        self.assertTrue(all(step["evidence"] for step in path))

    def test_type_change_has_explanation(self):
        result = self.check(ALTER)
        self.assertEqual(result["decision"], "REVIEW")
        self.assertEqual(result["lineage"]["impacted_count"], 3)

    def test_stale_future_and_wrong_database_require_review(self):
        self.assertEqual(self.check(ADD, "AnotherDb")["code"], "database_mismatch")
        self.payload["captured_at"] = (NOW - timedelta(hours=25)).isoformat()
        self.assertEqual(self.check(ADD)["code"], "stale_snapshot")
        self.payload["captured_at"] = (NOW + timedelta(minutes=6)).isoformat()
        self.assertEqual(self.check(ADD)["code"], "future_snapshot")

    def test_incomplete_empty_or_indirect_lineage_requires_review(self):
        self.assertEqual(self.check(ADD.replace("sales.Orders", "sales.PendingOrders"))["decision"], "REVIEW")
        self.payload["nodes"][-2]["coverage"] = "partial"
        result = self.check(ADD)
        self.assertEqual(result["decision"], "REVIEW")
        self.assertEqual(result["lineage"]["coverage_gaps"], ["revenue_report"])

    def test_unknown_collation_and_identifiers_require_review(self):
        self.assertEqual(self.check(ADD.replace("Orders", "orders"))["code"], "unknown_table")
        self.payload["identifier_matching"] = "unknown"
        self.assertEqual(self.check(ADD)["code"], "unknown_identifier_matching")

    def test_known_duplicate_and_unverified_projection(self):
        self.assertEqual(self.check(ADD.replace("Channel", "NetAmount"))["code"], "column_already_exists")
        self.payload["tables"][0]["explicit_projections_verified"] = False
        self.assertEqual(self.check(ADD)["code"], "incomplete_addition_coverage")

    def test_add_nullability_must_be_explicit(self):
        for sql in [ADD.replace(" NULL;", ";"), ADD.replace(" NULL;", " NOT NULL;")]:
            self.assertEqual(self.check(sql)["code"], "addition_requires_review")

    def test_cycle_and_diamond_find_each_asset_once(self):
        self.payload["edges"].extend([
            {"from": "net_amount", "to": "sales_model", "evidence": "Alternate path"},
            {"from": "sales_model", "to": "sales_view", "evidence": "Cycle"},
        ])
        result = self.check(DROP)
        self.assertEqual(result["lineage"]["impacted_count"], 3)
        report = next(asset for asset in result["lineage"]["impacted"] if asset["kind"] == "report")
        self.assertEqual([edge["to"] for edge in report["path"]], ["sales_model", "revenue_report"])

    def test_invalid_snapshot_is_rejected(self):
        dangling = copy.deepcopy(self.payload)
        dangling["edges"][0]["to"] = "missing"
        reused = copy.deepcopy(self.payload)
        reused["tables"][0]["columns"]["Another"] = "net_amount"
        bad_time = copy.deepcopy(self.payload)
        bad_time["captured_at"] = "2026-12-10"
        invalid = [dangling, reused, bad_time, {**self.payload, "version": 2}]
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(SnapshotError):
                snapshot(payload)
        with self.assertRaises(SnapshotError):
            load_snapshot(b'{"version":1,"version":2}')


class CliTests(unittest.TestCase):
    def test_packaged_cli_and_exit_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(fixture(datetime.now(UTC))), encoding="utf-8")
            command = [
                sys.executable, "-m", "dataguard.cli", "check", "--database", "RetailDemo",
                "--snapshot", str(path), "-",
            ]
            for sql, expected in [(ADD, 0), (ALTER, 2), (DROP, 3)]:
                with self.subTest(sql=sql):
                    result = subprocess.run(command, input=sql, text=True, capture_output=True, check=False)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    self.assertIn("decision", json.loads(result.stdout))
            path.write_text("{}", encoding="utf-8")
            result = subprocess.run(command, input=ADD, text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Invalid snapshot", result.stderr)
