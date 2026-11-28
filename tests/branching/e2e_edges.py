"""Additional real-MCP lifecycle checks on a dedicated deployment (see e2e.py)."""

import asyncio
from datetime import datetime, timezone
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openGauss_mcp_server.branching.service import BranchService


async def main():
    fixture = BranchService()
    prefix = "edge_" + datetime.now(timezone.utc).strftime("%H%M%S")
    log = os.environ["BRANCH_E2E_LOG"]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "openGauss_mcp_server.branching"], env=dict(os.environ)
    )
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()

            async def call(tool, error=False, **args):
                response = await session.call_tool(tool, args)
                assert not response.isError, response
                result = response.structuredContent or json.loads(response.content[0].text)
                with open(log, "a") as f:
                    f.write(
                        json.dumps({"tool": tool, "args": args, "result": result}, default=str)
                        + "\n"
                    )
                assert (result.get("status") == "error") == error, result
                print("PASS", tool, args.get("branch_name", ""), flush=True)
                return result

            # Omitted enable_oggit, as opposed to explicitly false.
            branch = prefix + "_default"
            await call("og_create_branch", parent_branch_name="main", branch_name=branch)
            assert (
                await call("og_execute_sql", branch_name=branch, sql="SHOW neon.oggit_enabled")
            )["rows"] == [["off"]]
            await call(
                "og_create_branch", error=True, parent_branch_name="main", branch_name=branch
            )
            ep = fixture.endpoint(fixture.mapping(branch))
            await asyncio.to_thread(fixture.client.cli, "endpoint", "stop", ep["endpoint_id"])
            rows = (await call("og_list_branches"))["branches"]
            assert (
                next(r for r in rows if r["branch_name"] == branch)["compute_status"] == "stopped"
            )
            await call("og_execute_sql", error=True, branch_name=branch, sql="SELECT 1")
            await call("og_delete_branch", branch_name=branch)
            # A storage branch without any compute must be discoverable/deletable.
            parent = fixture.mapping("main")
            orphan = prefix + "_orphan"
            await asyncio.to_thread(
                fixture.client.api,
                "POST",
                "/v1/timeline/branch",
                {
                    "branch_name": orphan,
                    "tenant_id": parent["tenant_id"],
                    "ancestor_timeline_id": parent["timeline_id"],
                },
            )
            rows = (await call("og_list_branches"))["branches"]
            assert next(r for r in rows if r["branch_name"] == orphan)["compute_status"] == "none"
            await call("og_execute_sql", error=True, branch_name=orphan, sql="SELECT 1")
            await call("og_delete_branch", branch_name=orphan)
            # Multiple compute records are returned in one branch row, but SQL rejects ambiguity.
            branch = prefix + "_multiple"
            await call("og_create_branch", parent_branch_name="main", branch_name=branch)
            await asyncio.to_thread(
                fixture.client.cli,
                "endpoint",
                "create",
                prefix + "-extra",
                "--branch-name",
                branch,
                "--tenant-id",
                parent["tenant_id"],
            )
            rows = (await call("og_list_branches"))["branches"]
            row = next(r for r in rows if r["branch_name"] == branch)
            assert len(row["computes"]) == 2 and row["compute_status"] == "multiple"
            await call("og_execute_sql", error=True, branch_name=branch, sql="SELECT 1")
            await call("og_delete_branch", branch_name=branch)
            await call(
                "og_pitr_branch",
                error=True,
                source_branch_name="main",
                branch_name=prefix + "_future",
                timestamp="2099-01-01T00:00:00Z",
            )
            await call(
                "og_pitr_branch",
                error=True,
                source_branch_name="main",
                branch_name=prefix + "_naive",
                timestamp="2026-11-20T01:00:00",
            )
            await call(
                "og_create_branch", error=True, parent_branch_name="main", branch_name="../invalid"
            )
            rows = (await call("og_list_branches"))["branches"]
            assert not any(r["branch_name"].startswith(prefix) for r in rows)
            print("ALL EDGE CHECKS PASSED", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
