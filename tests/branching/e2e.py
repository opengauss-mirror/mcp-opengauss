"""Opt-in real stdio MCP acceptance test against a dedicated Docker deployment.

Source its deployment environment first, then run this file with the project's Python.
It creates e2e_* branches and only deletes branches created by this run. Logs are JSONL.
"""

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    prefix = "e2e_" + datetime.now(timezone.utc).strftime("%H%M%S")
    log = Path(os.environ.get("BRANCH_E2E_LOG", "branching-e2e.jsonl"))
    created = []
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "openGauss_mcp_server.branching"], env=dict(os.environ)
    )
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert len(tools.tools) == 13
            print("PASS tools/list: 13 tools", flush=True)

            async def call(tool, expect_error=False, **args):
                start = time.monotonic()
                response = await session.call_tool(tool, args)
                if response.isError:
                    raise AssertionError(str(response))
                result = response.structuredContent
                if result is None:
                    result = json.loads(response.content[0].text)
                with log.open("a") as f:
                    f.write(
                        json.dumps(
                            {
                                "tool": tool,
                                "args": args,
                                "result": result,
                                "seconds": round(time.monotonic() - start, 2),
                            },
                            default=str,
                        )
                        + "\n"
                    )
                if expect_error:
                    assert result.get("status") == "error", result
                else:
                    assert result.get("status") != "error", result
                print(
                    "PASS",
                    tool,
                    args.get("branch_name") or args.get("target_branch_name") or "",
                    flush=True,
                )
                return result

            async def sql(branch, query, params=None):
                return await call("og_execute_sql", branch_name=branch, sql=query, params=params)

            async def create(parent, suffix, enabled=False):
                branch = prefix + suffix
                created.append(branch)
                r = await call(
                    "og_create_branch",
                    parent_branch_name=parent,
                    branch_name=branch,
                    enable_oggit=enabled,
                )
                assert r["status"] == "ready"
                r = await sql(branch, "SELECT current_setting('neon.oggit_enabled')")
                assert r["rows"][0][0] == ("on" if enabled else "off")
                return branch

            # main is an isolated test fixture, with Oggit already enabled through docker_local.
            await call("og_list_branches")
            await call(
                "og_execute_sql", expect_error=True, branch_name="does_not_exist", sql="SELECT 1"
            )
            await call(
                "og_execute_sql",
                expect_error=True,
                branch_name="main",
                tenant_id="wrong",
                sql="SELECT 1",
            )
            plain = await create("main", "_plain")
            await sql(plain, "CREATE TABLE mcp_isolation(id int PRIMARY KEY, value text)")
            await sql(
                plain, "INSERT INTO mcp_isolation VALUES (%s,%s) RETURNING id", [1, "bound ' value"]
            )
            await sql(plain, "WITH x AS (SELECT * FROM mcp_isolation) SELECT * FROM x")
            r = await sql("main", "SELECT count(*) FROM pg_tables WHERE tablename='mcp_isolation'")
            assert r["rows"][0][0] == 0
            await call(
                "og_diff_branches",
                expect_error=True,
                source_branch_name=plain,
                target_branch_name="main",
            )
            await call(
                "og_merge_branches",
                expect_error=True,
                source_branch_name=plain,
                target_branch_name="main",
            )
            grand = await create(plain, "_grand")
            r = await call("og_get_branch_relations", branch_name=grand)
            assert r["ancestors"] == [plain, "main"]
            await call("og_delete_branch", expect_error=True, branch_name=plain)
            await call("og_delete_branch", branch_name=grand)
            created.remove(grand)
            await call("og_delete_branch", branch_name=plain)
            created.remove(plain)

            table = prefix + "_data"
            await sql("main", f"CREATE TABLE {table}(id int PRIMARY KEY, value text)")
            await sql(
                "main",
                f"INSERT INTO {table} VALUES (1,'base'),(2,'base'),(3,'base'),(4,'base'),(5,'base')",
            )
            # Backend chooses its own incremental window; wait only for asynchronous WAL ingestion.
            await asyncio.sleep(3)
            child = await create("main", "_oggit", True)
            await sql(child, f"INSERT INTO {table} VALUES (10,'child')")
            await asyncio.sleep(3)
            await call("og_diff_branches", source_branch_name=child, target_branch_name="main")
            merged = await call(
                "og_merge_branches", source_branch_name=child, target_branch_name="main"
            )
            assert merged["merge"]["status"] == "applied", merged
            assert (await sql("main", f"SELECT value FROM {table} WHERE id=10"))["rows"] == [
                ["child"]
            ]

            # Four conflicts exercise all three resolutions and the custom SQL path in one merge.
            await sql("main", f"UPDATE {table} SET value='ours' WHERE id<=4")
            await sql(child, f"UPDATE {table} SET value='theirs' WHERE id<=4")
            await asyncio.sleep(3)
            merged = await call(
                "og_merge_branches",
                source_branch_name=child,
                target_branch_name="main",
                strategy="manual",
            )
            assert merged["merge"]["status"] == "blocked", merged
            mid = merged["merge"]["merge_id"]
            await call("og_get_merge_status", target_branch_name="main", merge_id=mid)
            await call("og_delete_branch", expect_error=True, branch_name=child)
            conflicts = await call(
                "og_list_merge_conflicts", target_branch_name="main", merge_id=mid
            )
            rows = [
                line.split("\t") for line in conflicts["lines"] if line.split("\t")[0].isdigit()
            ]
            assert len(rows) == 4, rows
            for row in rows:
                key = json.loads(next(field[4:] for field in row if field.startswith("key=")))
                row_id = int(key["id"])
                args = (
                    {"resolution": {1: "ours", 2: "theirs", 3: "skip"}[row_id]}
                    if row_id < 4
                    else {"custom_sql": f"UPDATE public.{table} SET value='custom' WHERE id=4"}
                )
                await call(
                    "og_resolve_merge_conflict",
                    target_branch_name="main",
                    merge_id=mid,
                    conflict_id=int(row[0]),
                    **args,
                )
            continued = await call("og_continue_merge", target_branch_name="main", merge_id=mid)
            assert continued["merge"]["status"] == "applied", continued
            values = (await sql("main", f"SELECT id,value FROM {table} WHERE id<=4 ORDER BY id"))[
                "rows"
            ]
            assert values == [[1, "ours"], [2, "theirs"], [3, "ours"], [4, "custom"]], values

            await sql("main", f"UPDATE {table} SET value='abort_ours' WHERE id=5")
            await sql(child, f"UPDATE {table} SET value='abort_theirs' WHERE id=5")
            await asyncio.sleep(3)
            merged = await call(
                "og_merge_branches",
                source_branch_name=child,
                target_branch_name="main",
                strategy="manual",
            )
            assert merged["merge"]["status"] == "blocked", merged
            mid = merged["merge"]["merge_id"]
            await call("og_abort_merge", target_branch_name="main", merge_id=mid)
            status = await call("og_get_merge_status", target_branch_name="main", merge_id=mid)
            assert status["merge"]["status"] == "aborted", status
            await sql("main", f"UPDATE {table} SET value='after_abort' WHERE id=5")
            await call("og_delete_branch", branch_name=child)
            created.remove(child)

            # A timestamp between committed writes must recover the earlier data only.
            await sql("main", f"INSERT INTO {table} VALUES (20,'before_pitr')")
            await asyncio.sleep(2)
            timestamp = (await sql("main", "SELECT clock_timestamp()::text"))["rows"][0][0]
            await asyncio.sleep(2)
            await sql("main", f"INSERT INTO {table} VALUES (21,'after_pitr')")
            await asyncio.sleep(3)
            recovery = prefix + "_pitr"
            created.append(recovery)
            await call(
                "og_pitr_branch",
                source_branch_name="main",
                branch_name=recovery,
                timestamp=timestamp,
            )
            values = (await sql(recovery, f"SELECT id FROM {table} WHERE id>=20 ORDER BY id"))[
                "rows"
            ]
            assert values == [[20]], values
            assert (await sql(recovery, "SELECT current_setting('neon.oggit_enabled')"))[
                "rows"
            ] == [["off"]]
            relations = await call("og_get_branch_relations", branch_name=recovery)
            assert relations["parent_branch_name"] == "main"
            await call("og_delete_branch", branch_name=recovery)
            created.remove(recovery)
            await sql("main", f"DROP TABLE {table}")
            final = await call("og_list_branches")
            assert not any(r["branch_name"].startswith(prefix) for r in final["branches"])
            print("ALL E2E CHECKS PASSED", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
