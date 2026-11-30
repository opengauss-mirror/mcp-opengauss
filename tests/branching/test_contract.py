import asyncio

import pytest
from mcp.server.fastmcp import FastMCP

from openGauss_mcp_server.branching.client import BranchError, DockerClient
from openGauss_mcp_server.branching.service import BranchService, command_result
from openGauss_mcp_server.branching.tools import register_tools


class FakeClient:
    env = {}
    host = "localhost"

    def __init__(self):
        self.calls = []

    def clean(self, value):
        return value

    def api(self, method, path, body=None, query=None):
        self.calls.append((method, path, body, query))
        if path == "/v1/mappings":
            return {
                "parent": {"tenant_id": "t", "timeline_id": "p"},
                "child": {"tenant_id": "t", "timeline_id": "c"},
            }
        if path == "/v1/endpoint":
            return {
                "endpoints": [
                    {"endpoint_id": x, "tenant_id": "t", "timeline_id": y, "status": "Running"}
                    for x, y in [("ep1", "p"), ("ep2", "c")]
                ]
            }
        return {"status": "ok", "lines": []}


@pytest.mark.parametrize("action", ["diff", "merge"])
def test_incremental_is_always_explicit(action):
    client = FakeClient()
    BranchService(client).compare(action, "child", "parent")
    assert client.calls[-1][2]["incremental_oggit"] is True
    assert client.calls[-1][2]["database"] == "postgres"


def test_tenant_mismatch_stops_before_mutation():
    client = FakeClient()
    with pytest.raises(BranchError, match="different tenant"):
        BranchService(client).compare("merge", "child", "parent", tenant_id="wrong")
    assert all(c[0] == "GET" for c in client.calls)


def test_business_status_is_not_wrapper_status():
    result = command_result(
        {
            "status": "ok",
            "lines": ["oggit.merge\tmerge_id=backend-id\tstatus=blocked\tconflicts=2\tapplied=0"],
        }
    )
    assert result["status"] == "ok"
    assert result["merge"] == {
        "merge_id": "backend-id",
        "status": "blocked",
        "conflicts": 2,
        "applied": 0,
    }
    assert "merge" not in command_result({"status": "ok", "lines": ["unknown format"]})


def test_resolution_and_target_mapping():
    client = FakeClient()
    service = BranchService(client)
    with pytest.raises(BranchError, match="exactly one"):
        service.merge_action(
            "resolve", "parent", "id", conflict_id=1, resolution="ours", custom_sql="select 1"
        )
    service.merge_action("resolve", "parent", "id", conflict_id=1, custom_sql="select 1")
    body = client.calls[-1][2]
    assert body["target_branch"] == "parent" and "target_endpoint" not in body
    assert body["custom_sql"] == "select 1" and "resolution" not in body


def test_credentials_are_removed_from_cli_text_and_objects():
    client = DockerClient.__new__(DockerClient)
    client.secrets = ["secret-password"]
    result = client.clean(
        {
            "password": "x",
            "auth_token": "y",
            "stdout": '{"auth_token":"jwt", "endpoint_storage_token": "other"}\npostgresql://u:secret-password@host/db',
        }
    )
    assert "password" not in result and "auth_token" not in result
    assert (
        "jwt" not in result["stdout"]
        and "other" not in result["stdout"]
        and "secret-password" not in result["stdout"]
    )


def test_real_registry_and_invocation():
    class Service:
        client = FakeClient()

        def list_branches(self, tenant_id=None):
            return {"branches": [], "tenant_id": tenant_id}

    async def check():
        app = FastMCP("contract")
        register_tools(app, Service())
        tools = await app.list_tools()
        assert len(tools) == 13
        by_name = {t.name: t for t in tools}
        for tool in tools:
            assert "idempotency_key" not in tool.inputSchema["properties"]
        for tool in ["og_diff_branches", "og_merge_branches"]:
            assert (
                not {"mode", "incremental_oggit"} & by_name[tool].inputSchema["properties"].keys()
            )
        for tool in ["og_create_branch", "og_pitr_branch"]:
            assert by_name[tool].inputSchema["properties"]["enable_oggit"]["default"] is False
        result = await app.call_tool("og_list_branches", {"tenant_id": "t"})
        content = result[0] if isinstance(result, tuple) else result
        assert '"tenant_id": "t"' in content[0].text or '"tenant_id":"t"' in content[0].text

    asyncio.run(check())


def test_missing_and_ambiguous_compute_never_fall_back():
    client = FakeClient()
    service = BranchService(client)
    with pytest.raises(BranchError, match="does not exist"):
        service.execute_sql("missing", "SELECT 1")
    service.endpoints = lambda mapping: [{"status": "Running"}, {"status": "Running"}]
    with pytest.raises(BranchError, match="unambiguous"):
        service.execute_sql("parent", "SELECT 1")


def test_unmapped_ancestor_is_not_a_root():
    client = FakeClient()
    original = client.api

    def api(method, path, body=None, query=None):
        if path == "/v1/endpoint":
            return {"endpoints": []}
        if path == "/v1/timeline":
            return {
                "timelines": [
                    {
                        "tenant_id": "t",
                        "timeline_id": "p",
                        "ancestor_timeline_id": "unknown",
                        "ancestor_lsn": "0/123",
                        "state": "Active",
                    },
                    {
                        "tenant_id": "t",
                        "timeline_id": "c",
                        "ancestor_timeline_id": "p",
                        "ancestor_lsn": "0/456",
                        "state": "Active",
                    },
                ]
            }
        return original(method, path, body, query)

    client.api = api
    rows = BranchService(client).list_branches()["branches"]
    assert rows[0]["parent_mapping_status"] == "unmapped"
    assert rows[0]["ancestor_timeline_id"] == "unknown"
    assert all(r["compute_status"] == "none" for r in rows)


def test_timezone_required_before_pitr_mutation():
    client = FakeClient()
    with pytest.raises(BranchError, match="timezone"):
        BranchService(client).create("parent", "new", timestamp="2026-11-20T10:00:00")
    assert all(call[0] == "GET" for call in client.calls)


def test_partial_create_exposes_stage_and_confirmed_resources():
    client = FakeClient()
    client.cli = lambda *args: (_ for _ in ()).throw(BranchError("timeout", outcome_unknown=True))
    service = BranchService(client)
    service.list_branches = lambda *args: {
        "branches": [{"branch_name": "new", "compute_status": "none"}]
    }
    result = service.create("parent", "new")
    assert result["status"] == "error"
    assert result["failed_step"] == "endpoint_create"
    assert result["completed_steps"][0]["step"] == "timeline_branch"
    assert result["observed_branches"][0]["branch_name"] == "new"
    assert result["outcome_unknown"] is True
    assert sum(c[0] == "POST" for c in client.calls) == 1


def test_http_timeout_does_not_retry(monkeypatch):
    from openGauss_mcp_server.branching import client as module

    client = DockerClient.__new__(DockerClient)
    client.url, client.token, client.timeout, client.secrets = "http://localhost:1", None, 1, []
    calls = []

    def timeout(*args, **kwargs):
        calls.append(args)
        raise TimeoutError("timeout")

    monkeypatch.setattr(module.request, "urlopen", timeout)
    with pytest.raises(BranchError) as raised:
        client.api("POST", "/v1/branch/merge", {})
    assert raised.value.outcome_unknown and len(calls) == 1


def test_cleanup_rejects_shared_directory(tmp_path):
    client = DockerClient.__new__(DockerClient)
    client.compose_dir = tmp_path
    client.container = lambda endpoint: None
    with pytest.raises(BranchError, match="outside"):
        client.cleanup(
            {
                "container_name": "c",
                "data_dir": ".neon/shared_remote_storage",
                "service_name": "shared_remote_storage",
            }
        )


def test_legacy_registry_is_opt_in():
    import os
    import subprocess
    import sys

    script = "import asyncio,json; from openGauss_mcp_server.server import app; print(json.dumps([t.name for t in asyncio.run(app.list_tools())]))"
    env = dict(os.environ, OPENGAUSS_ENABLE_BRANCHING="false")
    import json

    before = json.loads(subprocess.check_output([sys.executable, "-c", script], env=env, text=True))
    env["OPENGAUSS_ENABLE_BRANCHING"] = "true"
    after = json.loads(subprocess.check_output([sys.executable, "-c", script], env=env, text=True))
    assert set(before) <= set(after) and len(after) == len(before) + 13
    assert not any(t.startswith("og_") for t in before)
