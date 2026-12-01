# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# mcp-opengauss is licensed under Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#          http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
# EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
# MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
# See the Mulan PSL v2 for more details.

"""Blocking deployment I/O. Tool entry points run it in worker threads."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib import error, parse, request


class BranchError(RuntimeError):
    def __init__(self, message, *, outcome_unknown=False, details=None):
        super().__init__(message)
        self.outcome_unknown = outcome_unknown
        self.details = details


class DockerClient:
    def __init__(self):
        script = os.environ.get("OPENGAUSS_DOCKER_LOCAL", "")
        if not script or not Path(script).is_absolute() or not Path(script).is_file():
            raise BranchError(
                "OPENGAUSS_DOCKER_LOCAL must name the deployment's absolute bin/docker_local path"
            )
        self.script = Path(script).resolve()
        self.compose_dir = self.script.parent.parent
        self.env = dict(os.environ)
        runtime = self.compose_dir / "deployment.runtime.env"
        if runtime.is_file():
            # This is the same trusted deployment configuration sourced by docker_local.
            loaded = subprocess.run(
                [
                    "bash",
                    "-c",
                    'set -a; source "$1"; exec "$2" -c "import os,json; print(json.dumps(dict(os.environ)))"',
                    "runtime-env",
                    str(runtime),
                    sys.executable,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
            self.env.update(json.loads(loaded.stdout))
        self.url = self.env.get("DOCKER_CONTROL_PLANE_URL", "http://127.0.0.1:8080").rstrip("/")
        self.host = self.env.get("OPENGAUSS_BRANCH_HOST") or parse.urlsplit(self.url).hostname
        self.timeout = float(self.env.get("OPENGAUSS_BRANCH_TIMEOUT", "900"))
        self.token = self.env.get("DOCKER_CONTROL_PLANE_TOKEN") or self.env.get(
            "CONTROL_PLANE_JWT_TOKEN"
        )
        self.secrets = [
            v
            for k, v in self.env.items()
            if v and any(s in k.upper() for s in ("PASSWORD", "TOKEN", "SECRET"))
        ]

    def clean(self, value):
        if isinstance(value, dict):
            return {
                k: self.clean(v)
                for k, v in value.items()
                if not any(s in k.lower() for s in ("password", "token", "connstr"))
            }
        if isinstance(value, (list, tuple)):
            return [self.clean(v) for v in value]
        if isinstance(value, (memoryview, bytes, bytearray)):
            return {"encoding": "hex", "data": value.hex()}
        if isinstance(value, str):
            for secret in self.secrets:
                value = value.replace(secret, "[redacted]")
            value = re.sub(
                r'("[^"\n]*(?:token|password)[^"\n]*"\s*:\s*)"[^"\n]*"',
                r'\1"[redacted]"',
                value,
                flags=re.I,
            )
            value = re.sub(r"(postgres(?:ql)?://[^:\s/@]+:)[^@\s]+@", r"\1[redacted]@", value)
            return re.sub(
                r"(?i)(password\s*=\s*)(?:'[^']*'|\"[^\"]*\"|[^\s;]+)", r"\1[redacted]", value
            )
        return value

    def api(self, method, path, body=None, query=None):
        if query:
            path += "?" + parse.urlencode({k: v for k, v in query.items() if v is not None})
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = request.Request(
            self.url + path,
            method=method,
            headers=headers,
            data=json.dumps(body).encode() if body is not None else None,
        )
        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                payload = resp.read()
                return json.loads(payload) if payload else {}
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise BranchError(self.clean(f"{method} {path}: HTTP {exc.code}: {detail}")) from None
        except (OSError, ValueError) as exc:
            raise BranchError(self.clean(str(exc)), outcome_unknown=method != "GET") from None

    def run(self, argv, *, timeout=None):
        try:
            result = subprocess.run(
                argv,
                cwd=self.compose_dir,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise BranchError(
                "Operation timed out; backend outcome is unknown. Query branches/merge status before retrying.",
                outcome_unknown=True,
            ) from exc
        except OSError as exc:
            raise BranchError(self.clean(str(exc))) from None
        output = self.clean(
            {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
        )
        if result.returncode:
            raise BranchError("Deployment command failed", details=output)
        return output

    def cli(self, *args):
        return self.run([str(self.script), *map(str, args)])

    def container(self, endpoint):
        name = endpoint.get("container_name")
        if not name:
            raise BranchError("Endpoint has no container_name; cannot confirm Docker state")
        result = self.run(
            [
                "docker",
                "container",
                "ls",
                "-a",
                "--no-trunc",
                "--filter",
                f"name=^/{name}$",
                "--format",
                "{{json .}}",
            ]
        )
        rows = [json.loads(line) for line in result["stdout"].splitlines() if line.strip()]
        return next((r for r in rows if r["Names"] == name), None)

    def compute_directory(self, endpoint):
        raw = endpoint.get("data_dir") or ".neon/" + endpoint["service_name"]
        path = Path(raw)
        if not path.is_absolute():
            path = self.compose_dir / path
        root = (self.compose_dir / ".neon").resolve()
        resolved = path.resolve()
        # Only a direct compute data directory, never shared storage/configuration.
        if (
            path.is_symlink()
            or resolved.parent != root
            or resolved.name != endpoint["service_name"]
            or resolved.name
            in {
                "control_plane",
                "pageserver",
                "safekeeper",
                "shared_remote_storage",
                "endpoint_storage",
                "storage_controller_db",
            }
        ):
            raise BranchError(
                "Refusing cleanup outside this endpoint's compute directory",
                details={"path": str(path)},
            )
        return resolved

    @staticmethod
    def directory_identity(path):
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        return [info.st_dev, info.st_ino]

    def cleanup_target(self, endpoint, container):
        return {
            **{key: endpoint.get(key) for key in (
                "endpoint_id", "service_name", "container_name", "data_dir"
            )},
            "container_id": container["ID"] if container else None,
            "directory_identity": self.directory_identity(self.compute_directory(endpoint)),
        }

    def cleanup(self, endpoint):
        resolved = self.compute_directory(endpoint)
        name = endpoint["container_name"]
        identity = self.directory_identity(resolved)
        if identity is not None and identity != endpoint["directory_identity"]:
            raise BranchError("Compute directory changed since deletion started")
        container = self.container(endpoint)
        if container:
            if container["ID"] != endpoint["container_id"]:
                raise BranchError("Compute container changed since deletion started")
            self.run(["docker", "rm", container["ID"]])  # Never forcibly remove a running instance.
        helper = (
            "import importlib.util,sys; "
            "s=importlib.util.spec_from_file_location('docker_local',sys.argv[1]); "
            "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.safe_rmtree(sys.argv[2])"
        )
        if identity is not None:
            self.run([sys.executable, "-c", helper, str(self.script.with_suffix(".py")), str(resolved)])
        if self.container(endpoint) or resolved.exists():
            raise BranchError(
                "Compute cleanup incomplete", details={"container": name, "path": str(resolved)}
            )
        return {"container_removed": name, "data_directory_removed": str(resolved)}
