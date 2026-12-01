# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# mcp-opengauss is licensed under Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#          http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
# EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
# MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
# See the Mulan PSL v2 for more details.

"""Branch-name adaptation for the existing Docker control plane."""

from datetime import datetime
import re
from urllib.parse import quote
import uuid

import psycopg2

from .cleanup import CleanupJournal, task_id
from .client import BranchError, DockerClient


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise BranchError(
            "Branch name must contain 1-128 letters, digits, underscores, dots or hyphens, starting with a letter/digit"
        )
    return value


def command_result(raw):
    result = dict(raw)
    markers = []
    for line in raw.get("lines", []):
        if line.startswith("oggit.merge\t"):
            fields = dict(part.split("=", 1) for part in line.split("\t")[1:] if "=" in part)
            marker = {k: fields[k] for k in ("merge_id", "status") if k in fields}
            for key in ("conflicts", "applied", "pending"):
                if fields.get(key, "").isdigit():
                    marker[key] = int(fields[key])
            markers.append(marker)
    if markers:
        result["merge"] = markers[-1]
    else:
        result["business_result_note"] = (
            "No recognized oggit.merge marker; inspect raw lines. Wrapper status is not merge business status."
        )
    return result


class BranchService:
    def __init__(self, client=None, db_config=None):
        self.client = client or DockerClient()
        self.db_config = db_config

    def database(self, database):
        return database or self.client.env.get("OPENGAUSS_DBNAME") or "postgres"

    def mapping(self, branch_name, tenant_id=None):
        name(branch_name)
        mappings = self.client.api("GET", "/v1/mappings")
        mapping = mappings.get(branch_name)
        if not mapping:
            raise BranchError(f"Branch {branch_name!r} does not exist")
        if tenant_id and mapping["tenant_id"] != tenant_id:
            raise BranchError("Branch belongs to a different tenant")
        return mapping

    def endpoints(self, mapping):
        return [
            e
            for e in self.client.api("GET", "/v1/endpoint")["endpoints"]
            if e["tenant_id"] == mapping["tenant_id"] and e["timeline_id"] == mapping["timeline_id"]
        ]

    def endpoint(self, mapping):
        endpoints = self.endpoints(mapping)
        if len(endpoints) != 1:
            raise BranchError(f"Expected one unambiguous compute endpoint, found {len(endpoints)}")
        endpoint = endpoints[0]
        if endpoint.get("status", "").lower() != "running":
            raise BranchError(f"Compute is not Running: {endpoint.get('status', 'unknown')}")
        return endpoint

    def config(self, endpoint, database):
        config = (
            dict(self.db_config())
            if self.db_config
            else {
                "user": self.client.env.get("OPENGAUSS_USER"),
                "password": self.client.env.get("OPENGAUSS_PASSWORD"),
            }
        )
        if not config.get("user"):
            raise BranchError("OPENGAUSS_USER is required for branch SQL")
        if not endpoint.get("host_pg_port"):
            raise BranchError("Compute has no published SQL port")
        config.update(
            host=self.client.host,
            port=int(endpoint["host_pg_port"]),
            dbname=self.database(database),
            connect_timeout=15,
        )
        return config

    def sql_endpoint(self, endpoint, database, sql, params=None):
        conn = None
        try:
            conn = psycopg2.connect(**self.config(endpoint, database))
            with conn:
                with conn.cursor() as cursor:
                    # Validate every new connection, including ordinary SQL, against the mapping.
                    cursor.execute(
                        "SELECT current_setting('neon.tenant_id'), current_setting('neon.timeline_id')"
                    )
                    tenant, timeline = cursor.fetchone()
                    if tenant != endpoint["tenant_id"] or timeline != endpoint["timeline_id"]:
                        raise BranchError(
                            "SQL connection identity does not match the requested branch"
                        )
                    cursor.execute(sql, params)
                    result = {"rowcount": cursor.rowcount}
                    if cursor.description:
                        result["columns"] = [d[0] for d in cursor.description]
                        result["rows"] = cursor.fetchall()
                    return result
        except psycopg2.Error as exc:
            raise BranchError(
                self.client.clean(
                    str(exc) or f"{type(exc).__name__}: database connection/operation failed"
                ),
                outcome_unknown=isinstance(
                    exc, (psycopg2.OperationalError, psycopg2.InterfaceError)
                ),
            ) from None
        finally:
            if conn is not None:
                conn.close()

    def execute_sql(self, branch_name, sql, database=None, params=None, tenant_id=None):
        if not sql.strip():
            raise BranchError("SQL must not be empty")
        endpoint = self.endpoint(self.mapping(branch_name, tenant_id))
        return {
            "branch_name": branch_name,
            "database": self.database(database),
            **self.sql_endpoint(endpoint, database, sql, params),
        }

    def list_branches(self, tenant_id=None):
        mappings = self.client.api("GET", "/v1/mappings")
        endpoints = self.client.api("GET", "/v1/endpoint")["endpoints"]
        timeline_error = None
        try:
            timelines = self.client.api("GET", "/v1/timeline", query={"tenant_id": tenant_id})[
                "timelines"
            ]
        except BranchError as exc:
            timelines = []
            timeline_error = str(exc)
        branches = []
        for branch_name, mapping in mappings.items():
            if tenant_id and mapping["tenant_id"] != tenant_id:
                continue
            same = lambda r: (
                r.get("tenant_id", "").split("-")[0] == mapping["tenant_id"]
                and r.get("timeline_id") == mapping["timeline_id"]
            )
            shards = [t for t in timelines if same(t)]
            timeline = shards[0] if shards else {}
            ancestor = timeline.get("ancestor_timeline_id")
            parents = [
                n
                for n, m in mappings.items()
                if m["tenant_id"] == mapping["tenant_id"] and m["timeline_id"] == ancestor
            ]
            computes = []
            for e in filter(same, endpoints):
                compute = {k: e.get(k) for k in ("endpoint_id", "enable_oggit", "oggit_database")}
                compute.update(
                    compute_status=e.get("status", "unknown"),
                    connection_host=self.client.host,
                    connection_port=e.get("host_pg_port"),
                )
                try:
                    container = self.client.container(e)
                    compute["docker_status"] = container["State"] if container else "absent"
                    if not container or container["State"].lower() != "running":
                        compute["compute_status"] = "stopped"
                except BranchError as exc:
                    compute.update(compute_status="unknown", error=str(exc))
                computes.append(compute)
            row = {
                "branch_name": branch_name,
                **mapping,
                "ancestor_timeline_id": ancestor,
                "parent_branch_name": parents[0] if len(parents) == 1 else None,
                "ancestor_lsn": timeline.get("ancestor_lsn"),
                "parent_mapping_status": (
                    ("mapped" if parents else "unmapped")
                    if ancestor
                    else ("root" if shards else "unknown")
                ),
                "timeline_status": timeline.get("state", "unknown"),
                "computes": computes,
                "compute_status": (
                    "none"
                    if not computes
                    else computes[0]["compute_status"] if len(computes) == 1 else "multiple"
                ),
            }
            if len(computes) == 1:
                row.update(
                    {
                        k: computes[0][k]
                        for k in (
                            "enable_oggit",
                            "oggit_database",
                            "connection_host",
                            "connection_port",
                        )
                    }
                )
            if timeline_error or not shards:
                row["error"] = timeline_error or "Timeline not returned by storage query"
            branches.append(row)
        return {"branches": branches}

    def relations(self, branch_name=None, tenant_id=None):
        rows = self.list_branches(tenant_id)["branches"]
        if any("error" in r for r in rows):
            raise BranchError("Cannot confirm complete branch relations", details=rows)
        if branch_name is None:
            return {"branches": rows}
        self.mapping(branch_name, tenant_id)
        by_name = {r["branch_name"]: r for r in rows}
        row = by_name[branch_name]
        ancestors, seen = [], {branch_name}
        parent = row["parent_branch_name"]
        while parent and parent not in seen:
            seen.add(parent)
            ancestors.append(parent)
            parent = by_name[parent]["parent_branch_name"]
        descendants, queue = [], [branch_name]
        while queue:
            current = queue.pop(0)
            for candidate in rows:
                if (
                    candidate["parent_branch_name"] == current
                    and candidate["branch_name"] not in seen
                ):
                    child = candidate["branch_name"]
                    seen.add(child)
                    descendants.append(child)
                    queue.append(child)
        return {
            **row,
            "ancestors": ancestors,
            "descendants": descendants,
            "children": [r["branch_name"] for r in rows if r["parent_branch_name"] == branch_name],
        }

    def create(
        self, parent_branch_name, branch_name, enable_oggit=False, tenant_id=None, timestamp=None
    ):
        name(branch_name)
        parent = self.mapping(parent_branch_name, tenant_id)
        if branch_name in self.client.api("GET", "/v1/mappings"):
            raise BranchError("Branch name already exists")
        if timestamp is not None:
            try:
                parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                if parsed.utcoffset() is None:
                    raise ValueError()
                timestamp = parsed.isoformat()
            except ValueError:
                raise BranchError("timestamp must be ISO 8601 with a timezone") from None
        completed, stage = [], "pitr" if timestamp is not None else "timeline_branch"
        try:
            if timestamp is not None:
                output = self.client.cli(
                    "pitr",
                    branch_name,
                    "--parent",
                    parent_branch_name,
                    "--time",
                    timestamp,
                    "--tenant-id",
                    parent["tenant_id"],
                )
            else:
                output = self.client.api(
                    "POST",
                    "/v1/timeline/branch",
                    {
                        "branch_name": branch_name,
                        "tenant_id": parent["tenant_id"],
                        "ancestor_timeline_id": parent["timeline_id"],
                    },
                )
            completed.append({"step": stage, "result": output})
            stage = "endpoint_create"
            # Internal ID uses backend endpoint namespace only; branch names remain the public API.
            endpoint_id = "mcp-" + uuid.uuid4().hex[:16]
            args = [
                "endpoint",
                "create",
                endpoint_id,
                "--branch-name",
                branch_name,
                "--tenant-id",
                parent["tenant_id"],
            ]
            if enable_oggit:
                args += ["--enable-oggit", "--oggit-database", self.database(None)]
            output = self.client.cli(*args)
            created = self.endpoints(self.mapping(branch_name, parent["tenant_id"]))
            if len(created) != 1 or bool(created[0].get("enable_oggit")) != enable_oggit:
                raise BranchError("Created compute Oggit setting does not match request")
            completed.append({"step": stage, "result": output})
            stage = "endpoint_start"
            completed.append(
                {"step": stage, "result": self.client.cli("endpoint", "start", endpoint_id)}
            )
            stage = "verify_sql_identity"
            self.execute_sql(branch_name, "SELECT 1", tenant_id=parent["tenant_id"])
            completed.append({"step": stage})
            row = next(
                r
                for r in self.list_branches(parent["tenant_id"])["branches"]
                if r["branch_name"] == branch_name
            )
            return {
                "action": "pitr" if timestamp else "create",
                "status": "ready",
                "branch": row,
                "steps": completed,
            }
        except BranchError as exc:
            return self.partial(branch_name, stage, completed, exc)

    def partial(self, branch_name, stage, completed, exc):
        result = {
            "status": "error",
            "branch_name": branch_name,
            "failed_step": stage,
            "completed_steps": completed,
            "error": str(exc),
            "details": exc.details,
            "outcome_unknown": exc.outcome_unknown,
            "next_step": "Query og_list_branches before retrying; use og_delete_branch for existing partial resources.",
        }
        try:
            result["observed_branches"] = [
                r for r in self.list_branches()["branches"] if r["branch_name"] == branch_name
            ]
        except BranchError as observed:
            result["observation_error"] = str(observed)
        return result

    def check_merge_dependencies(self, mapping):
        # Inspect existing merge history on this tenant's computes before stopping anything.
        for e in self.client.api("GET", "/v1/endpoint")["endpoints"]:
            if e["tenant_id"] != mapping["tenant_id"] or not e.get("enable_oggit"):
                continue
            if e.get("status", "").lower() != "running":
                raise BranchError(
                    "Cannot verify merge dependencies while an Oggit compute in this tenant is stopped"
                )
            database = e.get("oggit_database") or self.database(None)
            exists = self.sql_endpoint(
                e,
                database,
                "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='oggit' AND c.relname='merge_history'",
            )
            if exists.get("rows"):
                active = self.sql_endpoint(
                    e,
                    database,
                    "SELECT merge_id::text, status FROM oggit.merge_history WHERE status IN ('planning','blocked') AND (child_timeline_id=%s OR parent_timeline_id=%s)",
                    [mapping["timeline_id"], mapping["timeline_id"]],
                )
                if active.get("rows"):
                    raise BranchError(
                        "Branch is referenced by an active merge; continue or abort it first",
                        details=active,
                    )

    def delete(self, branch_name, tenant_id=None, cleanup_id=None):
        name(branch_name)
        journal = CleanupJournal(self.client.compose_dir)
        mapping = None
        if cleanup_id is None:
            mapping = self.client.api("GET", "/v1/mappings").get(branch_name)
            if mapping and tenant_id and mapping["tenant_id"] != tenant_id:
                raise BranchError("Branch belongs to a different tenant")
            cleanup_id = task_id(mapping) if mapping else journal.pending(branch_name, tenant_id)
            if cleanup_id is None:
                raise BranchError(f"Branch {branch_name!r} does not exist")

        with journal.lock(cleanup_id):
            job = journal.load(cleanup_id)
            if job is None and mapping is None:
                raise BranchError("Cleanup task does not exist")
            if job and (job["branch_name"] != branch_name or (
                tenant_id and job["tenant_id"] != tenant_id
            )):
                raise BranchError("Cleanup task belongs to a different branch or tenant")
            return self.finish_delete(journal, cleanup_id, branch_name, mapping, job)

    def finish_delete(self, journal, cleanup_id, branch_name, mapping, job):
        if job is None:
            # Revalidate the original mapping after acquiring the task lock.
            current = self.mapping(branch_name, mapping["tenant_id"])
            if current["timeline_id"] != mapping["timeline_id"]:
                raise BranchError("Branch mapping changed before deletion")
            self.check_delete_children(mapping)
            self.check_merge_dependencies(mapping)

        completed = job["steps"] if job else []
        stage = job["phase"] if job else "stop_compute"
        try:
            if job is None:
                targets = []
                for endpoint in self.endpoints(mapping):
                    output = self.client.cli("endpoint", "stop", endpoint["endpoint_id"])
                    container = self.client.container(endpoint)
                    if container and container["State"].lower() == "running":
                        raise BranchError("Compute container did not stop")
                    targets.append(self.client.cleanup_target(endpoint, container))
                    completed.append({
                        "step": stage, "endpoint_id": endpoint["endpoint_id"], "result": output
                    })
                stage = "delete_timeline"
                job = {
                    "branch_name": branch_name, "tenant_id": mapping["tenant_id"],
                    "timeline_id": mapping["timeline_id"], "phase": stage,
                    "remaining": targets, "steps": completed,
                }
                journal.save(cleanup_id, job)

            if job["phase"] == "delete_timeline":
                live = self.timeline_rows(job)
                if any(t["timeline_id"] == job["timeline_id"] for t in live):
                    self.check_delete_children(job, live)
                    mappings = self.client.api("GET", "/v1/mappings")
                    if not self.same_timeline(mappings.get(branch_name, {}), job):
                        raise BranchError("Branch mapping changed before timeline deletion")
                    self.check_stopped_endpoints(job)
                    output = self.client.cli(
                        "timeline", "delete", job["timeline_id"], "--tenant-id", job["tenant_id"]
                    )
                    completed.append({"step": stage, "result": output})
                stage = "cleanup_compute"
                job["phase"] = stage
                journal.save(cleanup_id, job)

            if job["phase"] == "cleanup_compute":
                self.verify_deleted_timeline(job)
                while job["remaining"]:
                    target = job["remaining"][0]
                    self.check_cleanup_target(target)
                    completed.append({"step": stage, "result": self.client.cleanup(target)})
                    job["remaining"].pop(0)
                    journal.save(cleanup_id, job)
                job["phase"] = "deleted"
                journal.save(cleanup_id, job)

            return {
                "action": "delete", "status": "deleted", "branch_name": branch_name,
                "cleanup_id": cleanup_id, "steps": completed,
            }
        except BranchError as exc:
            result = self.partial(branch_name, stage, completed, exc)
            if job is not None:
                result["cleanup_id"] = cleanup_id
                result["next_step"] = (
                    "Retry og_delete_branch with branch_name and cleanup_id to resume this task."
                )
                result["cleanup_resources"] = [
                    {key: e.get(key) for key in (
                        "endpoint_id", "container_name", "data_dir", "service_name"
                    )}
                    for e in job["remaining"]
                ]
            return result

    @staticmethod
    def same_timeline(entry, mapping):
        return all(entry.get(key) == mapping[key] for key in ("tenant_id", "timeline_id"))

    def timeline_rows(self, mapping):
        return self.client.api(
            "GET", "/v1/timeline", query={"tenant_id": mapping["tenant_id"]}
        )["timelines"]

    def check_delete_children(self, mapping, timelines=None):
        if timelines is None:
            timelines = self.timeline_rows(mapping)
        children = [
            t["timeline_id"] for t in timelines
            if t.get("ancestor_timeline_id") == mapping["timeline_id"]
        ]
        if children:
            raise BranchError("Cannot delete a branch with child timelines; delete children first",
                              details=children)

    def check_stopped_endpoints(self, task):
        live = {e["endpoint_id"]: e for e in self.endpoints(task)}
        if live.keys() != {e["endpoint_id"] for e in task["remaining"]}:
            raise BranchError("Branch endpoints changed before timeline deletion")
        for target in task["remaining"]:
            endpoint = live[target["endpoint_id"]]
            container = self.client.container(endpoint)
            if container and container["State"].lower() == "running":
                raise BranchError("Compute restarted before timeline deletion")
            current = self.client.cleanup_target(endpoint, container)
            if current != target:
                raise BranchError("Compute resources changed before timeline deletion")

    def verify_deleted_timeline(self, task):
        mappings = self.client.api("GET", "/v1/mappings")
        if any(self.same_timeline(e, task) for e in mappings.values()) or self.endpoints(task):
            raise BranchError("Mapping or endpoint records remain for the original timeline")
        if any(t["timeline_id"] == task["timeline_id"] for t in self.timeline_rows(task)):
            raise BranchError("Storage still reports the original timeline")

    def check_cleanup_target(self, target):
        for endpoint in self.client.api("GET", "/v1/endpoint")["endpoints"]:
            if any(
                target.get(key) and endpoint.get(key) == target[key]
                for key in ("endpoint_id", "container_name", "service_name", "data_dir")
            ):
                raise BranchError("A registered endpoint now claims the original compute resources")

    def compare(
        self,
        action,
        source_branch_name,
        target_branch_name,
        database=None,
        source_schema="public",
        target_schema="public",
        tenant_id=None,
        strategy="fail",
    ):
        if strategy not in {"fail", "ours", "theirs", "manual"}:
            raise BranchError("strategy must be fail, ours, theirs or manual")
        source = self.mapping(source_branch_name, tenant_id)
        target = self.mapping(target_branch_name, tenant_id)
        if source["tenant_id"] != target["tenant_id"]:
            raise BranchError("Source and target must belong to the same tenant")
        body = {
            "source_endpoint": self.endpoint(source)["endpoint_id"],
            "target_endpoint": self.endpoint(target)["endpoint_id"],
            "database": self.database(database),
            "source_schema": source_schema,
            "target_schema": target_schema,
            "incremental_oggit": True,
        }
        if action == "merge":
            body["strategy"] = strategy
        return command_result(self.client.api("POST", f"/v1/branch/{action}", body))

    def merge_action(
        self,
        action,
        target_branch_name,
        merge_id,
        database=None,
        tenant_id=None,
        conflict_id=None,
        resolution=None,
        custom_sql=None,
    ):
        if not merge_id or len(merge_id) > 128:
            raise BranchError("merge_id is required")
        mapping = self.mapping(target_branch_name, tenant_id)
        self.endpoint(mapping)
        body = {
            "target_branch": target_branch_name,
            "tenant_id": mapping["tenant_id"],
            "database": self.database(database),
        }
        if action == "resolve":
            if (resolution is None) == (custom_sql is None):
                raise BranchError("Supply exactly one of resolution or custom_sql")
            if resolution is not None and resolution not in {"ours", "theirs", "skip"}:
                raise BranchError("resolution must be ours, theirs or skip")
            if custom_sql is not None and not custom_sql.strip():
                raise BranchError("custom_sql must not be empty")
            if conflict_id is None or conflict_id < 1:
                raise BranchError("conflict_id must be a positive integer")
            body.update(conflict_id=conflict_id)
            body.update({"resolution": resolution} if resolution else {"custom_sql": custom_sql})
        path = f"/v1/branch/merge/{quote(merge_id, safe='')}/{action}"
        raw = (
            self.client.api("GET", path, query=body)
            if action in {"status", "conflicts"}
            else self.client.api("POST", path, body)
        )
        return command_result(raw)
