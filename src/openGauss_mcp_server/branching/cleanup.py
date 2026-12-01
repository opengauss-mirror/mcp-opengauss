# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# mcp-opengauss is licensed under Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#          http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
# EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
# MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
# See the Mulan PSL v2 for more details.

"""Persist Docker cleanup work before deleting its control-plane records."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import re
from tempfile import NamedTemporaryFile

from .client import BranchError


def task_id(mapping):
    identity = json.dumps([mapping["tenant_id"], mapping["timeline_id"]])
    return hashlib.sha256(identity.encode()).hexdigest()


class CleanupJournal:
    def __init__(self, compose_dir):
        self.directory = compose_dir / ".mcp-branch-cleanup"

    @contextmanager
    def lock(self, cleanup_id):
        if not re.fullmatch(r"[0-9a-f]{64}", cleanup_id):
            raise BranchError("Invalid cleanup_id")
        try:
            self.directory.mkdir(mode=0o700, exist_ok=True)
            with (self.directory / f"{cleanup_id}.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise BranchError("Branch deletion is already in progress", details={
                        "cleanup_id": cleanup_id
                    }) from None
                yield
        except OSError as exc:
            raise BranchError("Cannot access branch cleanup journal", details={
                "cleanup_id": cleanup_id
            }) from exc

    def load(self, cleanup_id):
        try:
            return json.loads((self.directory / f"{cleanup_id}.json").read_text())
        except FileNotFoundError:
            return None
        except ValueError as exc:
            raise BranchError("Invalid cleanup journal record", details={
                "cleanup_id": cleanup_id
            }) from exc

    def pending(self, branch_name, tenant_id):
        matches = []
        for path in self.directory.glob("*.json"):
            job = self.load(path.stem)
            if (
                job
                and job["phase"] != "deleted"
                and job["branch_name"] == branch_name
                and (tenant_id is None or job["tenant_id"] == tenant_id)
            ):
                matches.append(path.stem)
        if len(matches) > 1:
            raise BranchError("Multiple pending jobs; specify cleanup_id", details={
                "cleanup_ids": matches
            })
        return next(iter(matches), None)

    def save(self, cleanup_id, job):
        with NamedTemporaryFile("w", dir=self.directory, delete=False) as stream:
            try:
                json.dump(job, stream)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(stream.name, self.directory / f"{cleanup_id}.json")
                directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                if os.path.exists(stream.name):
                    os.unlink(stream.name)
