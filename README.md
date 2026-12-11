# DataGuard Preflight

DataGuard reviews proposed SQL Server column changes against a lineage snapshot. It gives reviewers the dependency path from a changed column to a downstream view, pipeline, semantic model or report. The same decision is available in CI, over local HTTP and through MCP.

## Try it

Python 3.11 or newer.

```sh
python -m pip install .
dataguard demo
```

The synthetic demo shows a nullable addition that passes, a drop that fails because a Power BI report consumes the column, a type change that needs review, and an addition with incomplete coverage. It runs without database credentials.

```sh
python examples/make_demo_snapshot.py > demo-snapshot.json
dataguard validate-snapshot demo-snapshot.json
dataguard check --database RetailDemo --snapshot demo-snapshot.json examples/add_channel.sql
dataguard check --database RetailDemo --snapshot demo-snapshot.json examples/drop_net_amount.sql
```

The first check exits 0. The second exits 3 and the JSON shows `net_amount → sales_view → sales_model → revenue_report` with evidence on each edge. Use `-` in place of a SQL filename for stdin. Input SQL files use UTF-8.

## Decisions in CI

| Decision | Exit | Policy |
| --- | ---: | --- |
| PASS | 0 | A single explicitly nullable addition with a known table, verified column inventory and downstream projections, and complete reachable coverage. |
| REVIEW | 2 | Unsupported or unresolved input, stale lineage, missing coverage, a type change, or a drop with no recorded dependency. |
| FAIL | 3 | A drop has recorded dependencies, or the added column already exists. |
| Input error | 1 | The tool could not read or validate its inputs. |

CI should proceed only on exit 0. Archive the JSON if you need a review record. It includes the policy version, evaluation time, SQL and snapshot hashes, source, freshness, resolved change and evidence. Raw SQL and database rows are excluded from the result. Keep the input SQL and snapshot timestamped if you need to independently reproduce a review. Store the snapshot in a trusted location and pass the expected database name from CI configuration. Place approval and deployment in your existing change system.

Each invocation reviews a single `ALTER TABLE schema.table` statement. Supported actions are `ADD name type NULL`, `DROP COLUMN name` and `ALTER COLUMN name type [NULL|NOT NULL]`. Simple additions without explicit nullability and additions with `NOT NULL` require review. Regular ASCII identifiers and bracket quoting are supported. Unsupported statements, additional clauses, unsupported data types, multi-column changes, migrations with multiple statements, and `GO` batches require review. This is a limited T-SQL parser for the preflight policy. SQL Server remains responsible for SQL validity and executing approved migrations.

## Snapshot contract

The versioned JSON Schema ships at [snapshot.schema.json](src/dataguard/snapshot.schema.json), with a worked [demo snapshot](src/dataguard/demo_snapshot.json).

- Set `database` to the exact name of the intended database and `captured_at` to the actual ISO timestamp of the inventory. The default freshness window is 24 hours.
- Set `identifier_matching` to `binary` only after you verify that exact code-point matching is appropriate for the source identifiers. Use `unknown` for other cases. The tool requires exact spellings and does not emulate SQL Server collations.
- Map each schema and table to its node ID and each known column to a column node ID. Set `column_inventory_complete` only when all current columns are represented.
- Use edges in upstream-to-downstream order. Evidence should identify a dependency source such as a view definition, a model binding or a catalog record. Document database-local dependencies like constraints and indexes as well as reporting consumers.
- Use `partial` or `unknown` whenever outbound coverage has known or unassessed gaps. Use `complete` only within a defined, verified boundary. Flag terminal assets as complete only when you have verified their boundary.
- Set `explicit_projections_verified` only when all relevant table consumers have been checked for wildcard projections, implicit column ordering and other dependencies on the whole table shape. An empty graph does not certify that coverage by itself.
- Where OpenMetadata, a Power BI metadata export or an internal catalog provides the inputs, map those inputs to this contract and preserve their actual coverage. Version 0.1 uses supplied snapshots and includes a synthetic fixture. A live catalog connector and real Power BI tenant validation are future work.

The report counts every reachable asset and shows up to 50 paths and 50 coverage gaps. Each asset shows one shortest recorded path, capped at 64 edges with an explicit truncation flag. Graph traversal handles cycles and shared downstream assets.

## MCP

```sh
python -m pip install '.[mcp]'
dataguard-mcp --database RetailDemo --snapshot /absolute/path/to/demo-snapshot.json
```

Register the command and arguments with your local MCP client over stdio. For clients that take JSON configuration:

```json
{
  "mcpServers": {
    "dataguard": {
      "command": "dataguard-mcp",
      "args": ["--database", "RetailDemo", "--snapshot", "/absolute/path/to/demo-snapshot.json"]
    }
  }
}
```

The `review_sql_change(sql)` tool returns a structured preflight decision. Configure the snapshot path and database when you launch the process.

## Local HTTP API

```sh
python -m pip install '.[api]'
dataguard-api --database RetailDemo --snapshot demo-snapshot.json
```

```sh
curl --fail-with-body -H 'Content-Type: text/plain' \
  --data-binary @examples/drop_net_amount.sql http://127.0.0.1:8765/v1/preflight
```

The HTTP service listens on loopback. Successful evaluations return HTTP 200 with a `decision` field, including REVIEW and FAIL. An unavailable or invalid configured snapshot returns HTTP 503. The service assumes trusted local callers. Apply authentication and access controls outside DataGuard if you deploy it remotely.

## Develop and package

```sh
python -m pip install -e '.[api,mcp]'
python -m unittest discover -s tests -v
python -m pip install build twine
python -m build
python -m twine check dist/*
```

The supplied GitHub Actions workflow runs the tests and uploads validated Python distribution files. A matching version tag and a GitHub release can use those same files. Publishing to PyPI requires ownership of the distribution name and a configured publisher.

DataGuard 0.1 is a static preflight tool. It estimates downstream schema impact within the declared snapshot coverage. Plan cost, locking, execution and SQL access policies are outside this release.

## License

MIT. See [LICENSE](LICENSE).
