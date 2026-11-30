#!/usr/bin/env bash
# Download the upstream Docker runtime and start an isolated MCP test deployment.
set -euo pipefail
umask 077
MCP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEPLOY_DIR="${1:?Usage: bash tests/branching/prepare_docker.sh /absolute/new/deployment-directory}"
[[ "$DEPLOY_DIR" == /* ]] || { echo 'Deployment directory must be absolute' >&2; exit 1; }
[[ ! -e "$DEPLOY_DIR" && ! -L "$DEPLOY_DIR" ]] || { echo 'Use a new deployment directory; existing data will not be overwritten' >&2; exit 1; }
docker compose version >/dev/null
export BRANCH_TEST_COMPUTE_IMAGE="${BRANCH_TEST_COMPUTE_IMAGE:-og_compute:supabase}"
export BRANCH_TEST_STORAGE_IMAGE="${BRANCH_TEST_STORAGE_IMAGE:-og_storage:supabase}"
docker image inspect "$BRANCH_TEST_COMPUTE_IMAGE" "$BRANCH_TEST_STORAGE_IMAGE" >/dev/null
export MCP_ROOT DEPLOY_DIR
export BRANCH_TEST_PORT_OFFSET="${BRANCH_TEST_PORT_OFFSET:-0}"
export BRANCH_TEST_PROJECT="${BRANCH_TEST_PROJECT:-mcp_branching_validation}"
export BRANCH_TEST_SUBNET="${BRANCH_TEST_SUBNET:-172.43.0.0/20}"
project_filter="label=com.docker.compose.project=$BRANCH_TEST_PROJECT"
if [[ -n "$(docker ps -aq --filter "$project_filter")" ||
      -n "$(docker network ls -q --filter "$project_filter")" ]]; then
    echo 'BRANCH_TEST_PROJECT already exists; choose a separate Compose project' >&2
    exit 1
fi
python3 - <<'PY'
import ipaddress,json,os,socket,subprocess
wanted=ipaddress.ip_network(os.environ['BRANCH_TEST_SUBNET'])
ids=subprocess.check_output(['docker','network','ls','-q'],text=True).split()
if ids:
 for network in json.loads(subprocess.check_output(['docker','network','inspect',*ids])):
  for config in network.get('IPAM',{}).get('Config',[]) or []:
   subnet=config.get('Subnet')
   if subnet:
    other=ipaddress.ip_network(subnet)
    if wanted.version==other.version and wanted.overlaps(other):
     raise SystemExit('BRANCH_TEST_SUBNET overlaps an existing Docker network; choose another subnet')
offset = int(os.environ['BRANCH_TEST_PORT_OFFSET'])
for port in (48280, 45334, 45251, 49298, 47276, 49293):
 with socket.socket() as sock:
  sock.bind(('0.0.0.0', port + offset))
PY
NEON_REF="${BRANCH_TEST_NEON_REF:-neon_release_9129}"
RAW_BASE_URL="https://raw.gitcode.com/opengauss/neon/raw/$NEON_REF"
download_dir="$(mktemp -d "$(dirname "$DEPLOY_DIR")/.branching-download.XXXXXXXX")"
trap 'rm -rf -- "$download_dir"' EXIT
download() {
    local path="$1" target="$2"
    local -a options=(--proto '=https' -fsSL --connect-timeout 10 --max-time 90)
    curl "${options[@]}" "$RAW_BASE_URL/$path" -o "$target" ||
        curl "${options[@]}" --get --data-urlencode "ref=$NEON_REF" \
            "https://gitcode.com/api/v5/repos/opengauss/neon/raw/$path" -o "$target"
}
printf 'Downloading openGauss/neon deployment files (%s)\n' "$NEON_REF"
download deployment/deploy_docker/install.sh "$download_dir/install.sh"
RAW_BASE_URL="$RAW_BASE_URL" bash "$download_dir/install.sh"
runtime_dir="$download_dir/openGauss-branching-deploy"
# The upstream installer does not include the demonstration merge account settings.
download docker-compose/branch_diff_merge_env "$runtime_dir/docker-compose/branch_diff_merge_env"
mv -T --no-clobber -- "$runtime_dir" "$DEPLOY_DIR"
[[ ! -e "$runtime_dir" ]] || { echo 'Deployment directory already exists' >&2; exit 1; }
set -a
source "$DEPLOY_DIR/docker-compose/branch_diff_merge_env"
set +a
export BRANCH_MERGE_PASSWORD
python3 - <<'PY'
import os,shlex
from pathlib import Path
root=Path(os.environ['DEPLOY_DIR'])
p=root/'docker-compose/docker-compose.yml'
template = p.read_text()
subnet = os.environ['BRANCH_TEST_SUBNET']
if template.count('subnet: 172.30.0.0/20') != 1:
    raise SystemExit('Unexpected upstream Docker Compose subnet configuration')
p.write_text(template.replace('subnet: 172.30.0.0/20', 'subnet: ' + subnet))
offset = int(os.environ['BRANCH_TEST_PORT_OFFSET'])
runtime = {
    'NEON_IMAGE': os.environ['BRANCH_TEST_STORAGE_IMAGE'],
    'COMPUTE_IMAGE': os.environ['BRANCH_TEST_COMPUTE_IMAGE'],
    'COMPOSE_PROJECT_NAME': os.environ['BRANCH_TEST_PROJECT'],
    'DOCKER_CONTROL_PLANE_URL': f'http://127.0.0.1:{48280 + offset}',
    'STORAGE_CONTROLLER_HOST_HTTP': f'http://127.0.0.1:{45334 + offset}',
    'COMPUTE_REMOTE_HBA_CIDR': subnet,
    'BRANCH_MERGE_USER': os.environ.get('BRANCH_MERGE_USER', 'branch_merge'),
    'BRANCH_MERGE_PASSWORD': os.environ['BRANCH_MERGE_PASSWORD'],
}
for service, port in (
    ('DOCKER_CONTROL_PLANE', 48280), ('STORAGE_CONTROLLER', 45334),
    ('STORAGE_BROKER', 45251), ('PAGESERVER', 49298), ('SAFEKEEPER', 47276),
    ('ENDPOINT_STORAGE', 49293),
):
    suffix = '_HOST_HTTP_PORT' if service in ('PAGESERVER', 'SAFEKEEPER') else '_HOST_PORT'
    runtime[service + suffix] = str(port + offset)
(root/'docker-compose/deployment.runtime.env').write_text(''.join(k+'='+shlex.quote(v)+'\n' for k,v in runtime.items()))
mcp={
 'OPENGAUSS_DOCKER_LOCAL':str(root/'docker-compose/bin/docker_local'),
 'DOCKER_CONTROL_PLANE_URL':runtime['DOCKER_CONTROL_PLANE_URL'],
 'OPENGAUSS_USER':runtime['BRANCH_MERGE_USER'],'OPENGAUSS_PASSWORD':runtime['BRANCH_MERGE_PASSWORD'],
 'OPENGAUSS_DBNAME':'postgres','PYTHONPATH':str(Path(os.environ['MCP_ROOT'])/'src'),
}
(root/'mcp.env').write_text(''.join(k+'='+shlex.quote(v)+'\n' for k,v in mcp.items()))
(root/'mcp.env').chmod(0o600)
PY
# The wrapper loads the new runtime environment itself.
CLI="$DEPLOY_DIR/docker-compose/bin/docker_local"
LOG="$DEPLOY_DIR/deploy.log"
trap 'echo "Deployment failed; inspect $LOG. Existing partial resources are retained." >&2' ERR
printf 'Initializing deployment; log: %s\n' "$LOG"
"$CLI" init >>"$LOG" 2>&1
"$CLI" start >>"$LOG" 2>&1
python3 - <<'PY'
import json,os,time,urllib.request
port = 45334 + int(os.environ['BRANCH_TEST_PORT_OFFSET'])
for attempt in range(90):
 try:
  with urllib.request.urlopen(f'http://127.0.0.1:{port}/control/v1/node',timeout=5) as r:
   nodes=json.load(r)
  if any(n.get('availability')=='Active' for n in nodes):
   break
 except (OSError,ValueError):
  pass
 time.sleep(2)
else:
 raise SystemExit('Pageserver did not register within 180 seconds')
PY
"$CLI" tenant create --set-default >>"$LOG" 2>&1
"$CLI" endpoint create main --branch-name main --enable-oggit >>"$LOG" 2>&1
"$CLI" endpoint start main >>"$LOG" 2>&1
printf 'Deployment ready. Load %s/mcp.env before running the MCP tests.\n' "$DEPLOY_DIR"
