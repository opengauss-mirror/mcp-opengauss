#!/usr/bin/env bash
# stdout belongs to the MCP protocol; send diagnostics to stderr only.
set -euo pipefail
MCP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MCP_ENV_FILE="${1:?Usage: run_mcp.sh /absolute/deployment/mcp.env}"
[[ "$MCP_ENV_FILE" == /* && -f "$MCP_ENV_FILE" ]] || {
    echo 'Expected an absolute path to an existing deployment mcp.env' >&2
    exit 1
}
set -a
source "$MCP_ENV_FILE"
set +a
export PYTHONPATH="$MCP_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
exec "$MCP_ROOT/.venv/bin/python" -m openGauss_mcp_server.branching
