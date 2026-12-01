# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# mcp-opengauss is licensed under Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#          http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
# EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
# MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
# See the Mulan PSL v2 for more details.

"""Exactly thirteen branch tools. Registration never alters the legacy registry."""

import asyncio
from typing import Any, Literal

from .client import BranchError
from .service import BranchService


def register_tools(app, service=None):
    cached = service

    async def invoke(method, **kwargs):
        kwargs.pop("invoke", None)

        def work():
            nonlocal cached
            try:
                if cached is None:
                    cached = BranchService()
                result = getattr(cached, method)(**kwargs)
                return cached.client.clean(result)
            except BranchError as exc:
                result = {
                    "status": "error",
                    "error": str(exc),
                    "details": exc.details,
                    "outcome_unknown": exc.outcome_unknown,
                }
                return cached.client.clean(result) if cached else result

        return await asyncio.to_thread(work)

    @app.tool()
    async def og_execute_sql(
        branch_name: str,
        sql: str,
        database: str | None = None,
        params: list[Any] | dict[str, Any] | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        """Execute SQL on this branch with driver-bound params; never fall back to main."""
        return await invoke("execute_sql", **locals())

    @app.tool()
    async def og_create_branch(
        parent_branch_name: str,
        branch_name: str,
        enable_oggit: bool = False,
        tenant_id: str | None = None,
    ) -> dict:
        """Fork and start a compute; Oggit defaults to false even if enabled on the parent."""
        return await invoke("create", **locals())

    @app.tool()
    async def og_delete_branch(
        branch_name: str, tenant_id: str | None = None, cleanup_id: str | None = None
    ) -> dict:
        """Delete a branch and its compute. Pass a returned cleanup_id to resume the same deletion."""
        return await invoke("delete", **locals())

    @app.tool()
    async def og_diff_branches(
        source_branch_name: str,
        target_branch_name: str,
        database: str | None = None,
        source_schema: str = "public",
        target_schema: str = "public",
        tenant_id: str | None = None,
    ) -> dict:
        """Incremental Oggit diff only. Backend preconditions apply; no automatic enabling."""
        return await invoke("compare", action="diff", **locals())

    @app.tool()
    async def og_merge_branches(
        source_branch_name: str,
        target_branch_name: str,
        database: str | None = None,
        source_schema: str = "public",
        target_schema: str = "public",
        strategy: Literal["fail", "ours", "theirs", "manual"] = "fail",
        tenant_id: str | None = None,
    ) -> dict:
        """Incremental merge. ours=target, theirs=source. Read merge.status, not wrapper status."""
        return await invoke("compare", action="merge", **locals())

    @app.tool()
    async def og_pitr_branch(
        source_branch_name: str,
        branch_name: str,
        timestamp: str,
        enable_oggit: bool = False,
        tenant_id: str | None = None,
    ) -> dict:
        """Create/start a writable recovery branch at a timezone-qualified ISO timestamp."""
        return await invoke(
            "create",
            parent_branch_name=source_branch_name,
            branch_name=branch_name,
            timestamp=timestamp,
            enable_oggit=enable_oggit,
            tenant_id=tenant_id,
        )

    @app.tool()
    async def og_get_branch_relations(
        branch_name: str | None = None, tenant_id: str | None = None
    ) -> dict:
        """Read physical fork parents/children and ancestors/descendants from storage metadata."""
        return await invoke("relations", **locals())

    @app.tool()
    async def og_list_branches(tenant_id: str | None = None) -> dict:
        """List one entry per mapped branch, including stopped or absent computes."""
        return await invoke("list_branches", **locals())

    @app.tool()
    async def og_get_merge_status(
        target_branch_name: str,
        merge_id: str,
        database: str | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        """Read the backend merge business status in the explicitly selected target database."""
        return await invoke("merge_action", action="status", **locals())

    @app.tool()
    async def og_list_merge_conflicts(
        target_branch_name: str,
        merge_id: str,
        database: str | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        """Return backend conflict IDs, reasons and ours/theirs data in original lines."""
        return await invoke("merge_action", action="conflicts", **locals())

    @app.tool()
    async def og_resolve_merge_conflict(
        target_branch_name: str,
        merge_id: str,
        conflict_id: int,
        database: str | None = None,
        resolution: Literal["ours", "theirs", "skip"] | None = None,
        custom_sql: str | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        """Record exactly one of resolution/custom_sql; backend continue applies the decision."""
        return await invoke("merge_action", action="resolve", **locals())

    @app.tool()
    async def og_continue_merge(
        target_branch_name: str,
        merge_id: str,
        database: str | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        """Apply recorded decisions and continue; the merge may still be blocked."""
        return await invoke("merge_action", action="continue", **locals())

    @app.tool()
    async def og_abort_merge(
        target_branch_name: str,
        merge_id: str,
        database: str | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        """Abort using backend semantics; this does not undo unrelated prior writes."""
        return await invoke("merge_action", action="abort", **locals())
