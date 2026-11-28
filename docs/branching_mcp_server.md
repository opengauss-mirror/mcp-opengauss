# MCP + openGauss Docker 数据分支

openGauss 数据分支 MCP 将 Docker 部署的分支管理和 SQL 操作提供给 Cursor。用户可以按分支名称创建独立开发环境、查询或写入指定分支、比较和合并增量变更，也可以从历史时间点创建恢复分支。

## openGauss Docker 数据分支 + MCP + LLM 架构

MCP Server 根据分支名查找 `tenant_id`、`timeline_id` 和计算 endpoint。创建、删除、Diff、Merge 与 PITR 复用 Docker 控制面和部署命令。执行 SQL 时，MCP 使用 endpoint 发布的端口连接目标计算，并核对数据库返回的 tenant 和 timeline 标识。

## 快速搭建 openGauss 数据分支 MCP 应用

### 环境准备

- Docker 宿主机安装 Docker Compose v2 和 Python 3.11 或更高版本，MCP 运行账号具备调用 Docker 和部署脚本的权限。
- 准备已运行的 Docker 数据分支部署，或准备匹配宿主机架构的两张 openGauss Docker 数据分支镜像。创建专用测试部署还需要 `curl` 并可访问 GitCode。
- 在 Docker 宿主机准备可连接分支计算的 openGauss 数据库账号，并使用与 openGauss 兼容的 libpq 和 `psycopg2`。
- 客户端安装 Cursor。通过 SSH 接入时，先在客户端终端验证 SSH 可以非交互登录。

### 获取 openGauss 数据分支 MCP 源码

从 [mcp-opengauss 仓库](https://gitcode.com/opengauss/mcp-opengauss) 获取包含 `src/openGauss_mcp_server/branching/` 和 `tests/branching/` 的版本。在源码根目录创建独立入口使用的虚拟环境。

```bash
cd '<MCP_SOURCE_DIR>'
python3.11 -m venv .venv
.venv/bin/python -m pip install 'mcp>=1,<2' 'psycopg2>=2.9,<3'
```

### 配置参数

`<MCP_SOURCE_DIR>` 表示 MCP 源码目录，`<DEPLOY_DIR>` 表示 Docker 部署目录。配置客户端前，将两者替换为 MCP 运行主机上的实际绝对路径。

**接入已有部署。** 在部署目录准备权限为 `0600` 的 `mcp.env`，设置 `OPENGAUSS_DOCKER_LOCAL` 为该部署的 `docker-compose/bin/docker_local` 绝对路径，配置数据库账号，并按下表提供控制面地址和凭据。部署脚本使用的 `deployment.runtime.env` 与 `mcp.env` 应对应同一套容器和计算端口。

**创建专用测试部署。** 先按交付版本将计算和存储镜像拉取或导入本地，在 MCP 源码根目录运行以下命令。

```bash
DEPLOY_DIR="$HOME/branching-mcp-demo"
docker image inspect og_compute:supabase og_storage:supabase >/dev/null
bash tests/branching/prepare_docker.sh "$DEPLOY_DIR"
```

脚本用 `curl` 从 openGauss/neon 的 `neon_release_9129` 分支获取官方安装脚本和部署文件，然后用本地镜像启动控制面和存储，创建开启 Oggit 的 `main`。出现 `Deployment ready` 后，用 `$DEPLOY_DIR/mcp.env` 启动 MCP。该测试部署采用上游的演示账号。

可以用 `BRANCH_TEST_NEON_REF` 指定匹配镜像的发布分支或提交，用 `BRANCH_TEST_COMPUTE_IMAGE` 和 `BRANCH_TEST_STORAGE_IMAGE` 指定本地镜像。已有 Docker 测试栈时，为新栈指定独立的 `BRANCH_TEST_PROJECT`、`BRANCH_TEST_SUBNET` 和 `BRANCH_TEST_PORT_OFFSET`，端口偏移量会统一加到存储和控制面的宿主机端口上。

#### 本机 Stdio 模式

Cursor 与 Docker 部署同机时，在用户目录的 `.cursor/mcp.json` 中加入以下条目。

```json
{
  "mcpServers": {
    "opengauss_branching": {
      "command": "bash",
      "args": [
        "<MCP_SOURCE_DIR>/tests/branching/run_mcp.sh",
        "<DEPLOY_DIR>/mcp.env"
      ]
    }
  }
}
```

#### SSH Stdio 模式

客户端位于另一台机器时，可以由客户端通过 SSH 启动 Docker 宿主机上的 MCP。`<docker-ssh-host>` 填 SSH 配置中的主机别名或实际 `user@host`。脚本与配置文件路径均为远端路径。

```json
{
  "mcpServers": {
    "opengauss_branching": {
      "command": "ssh",
      "args": [
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "<docker-ssh-host>",
        "bash '<MCP_SOURCE_DIR>/tests/branching/run_mcp.sh' '<DEPLOY_DIR>/mcp.env'"
      ]
    }
  }
}
```

`run_mcp.sh` 加载 `mcp.env`，设置 `PYTHONPATH`，再以 `.venv/bin/python -m openGauss_mcp_server.branching` 启动独立 FastMCP 服务。客户端负责启动服务进程，标准输入输出传输 MCP 消息。

原 MCP 服务也可通过 `OPENGAUSS_ENABLE_BRANCHING=true` 将分支工具追加到原有工具集，并沿用原服务的 Stdio、SSE 或 Streamable HTTP 配置。若需要这些模式，参见 [openGauss MCP Server](openGauss_mcp_server.md)。

### 环境变量详解

| 变量名 | 说明 | 默认值或来源 |
| --- | --- | --- |
| `OPENGAUSS_DOCKER_LOCAL` | 目标 Docker 部署的 `bin/docker_local` 绝对路径 | 必填 |
| `DOCKER_CONTROL_PLANE_URL` | Docker 控制面地址 | `http://127.0.0.1:8080` |
| `DOCKER_CONTROL_PLANE_TOKEN` / `CONTROL_PLANE_JWT_TOKEN` | 控制面要求认证时使用的管理令牌 | 优先使用前者 |
| `OPENGAUSS_BRANCH_HOST` | MCP 主机可访问的分支计算宿主机地址 | 控制面 URL 的主机部分 |
| `OPENGAUSS_BRANCH_TIMEOUT` | 控制面 HTTP 调用和部署命令的默认超时，单位为秒 | `900` |
| `OPENGAUSS_USER` | 连接分支计算的数据库账号 | 执行 SQL 和需要 SQL 校验的操作时必填 |
| `OPENGAUSS_PASSWORD` | 分支数据库账号的密码 | 由部署配置提供 |
| `OPENGAUSS_DBNAME` | 分支 SQL 和合并工具使用的默认数据库 | `postgres`，工具可用 `database` 指定 |
| `OPENGAUSS_ENABLE_BRANCHING` | 在原 MCP 入口追加分支工具 | `false`，独立入口直接加载 13 项 |

把凭据保存在运行主机的 `mcp.env` 中，客户端配置只引用其路径。计算 SQL 端口由目标 endpoint 的 `host_pg_port` 决定。

## openGauss 数据分支 MCP 工具

独立入口通过 `tools/list` 发布以下 13 个工具。各工具均可传 `tenant_id` 以限定分支所属 tenant。

| 工具 | 主要参数 | 用途 |
| --- | --- | --- |
| `og_list_branches` | 无其他必填参数 | 查看分支、计算状态及可用连接信息，包含停止或尚无计算的分支 |
| `og_get_branch_relations` | `branch_name` 可选 | 查看目标分支的父分支、子分支、祖先与后代，省略名称时返回分支列表 |
| `og_create_branch` | `parent_branch_name`、`branch_name`、`enable_oggit` 可选 | 从父分支创建 timeline，启动计算并验证 SQL 身份，成功时返回 `ready`、分支信息和步骤 |
| `og_delete_branch` | `branch_name`，`cleanup_id` 可用于重试 | 检查子 timeline 和活动合并，停止计算，删除 timeline 并清理计算资源 |
| `og_execute_sql` | `branch_name`、`sql`，可选 `database`、`params` | 在指定分支执行 SQL，返回行数及适用的列名和结果行。支持 `%s` 或 `%(name)s` 驱动参数绑定 |
| `og_pitr_branch` | `source_branch_name`、`branch_name`、带时区的 `timestamp`，可选 `enable_oggit` | 从指定时间点创建并启动可写恢复分支 |
| `og_diff_branches` | 源和目标分支名，可选 `database`、`source_schema`、`target_schema` | 查看增量 Oggit 差异，schema 参数默认 `public` |
| `og_merge_branches` | Diff 的参数及可选 `strategy` | 将源分支的增量变更合入目标分支，默认策略 `fail` |
| `og_get_merge_status` | `target_branch_name`、`merge_id`，可选 `database` | 查询目标分支上的合并会话状态 |
| `og_list_merge_conflicts` | `target_branch_name`、`merge_id`，可选 `database` | 获取冲突 ID、原因和源目标数据 |
| `og_resolve_merge_conflict` | 目标分支、`merge_id`、正整数 `conflict_id`、可选 `database`，以及一种决议 | 记录 `resolution`（`ours`、`theirs`、`skip`）或 `custom_sql` |
| `og_continue_merge` | `target_branch_name`、`merge_id`，可选 `database` | 应用已登记的决议并继续合并 |
| `og_abort_merge` | `target_branch_name`、`merge_id`，可选 `database` | 中止合并会话 |

创建和 PITR 默认关闭新分支的 Oggit。用于增量 Diff 或 Merge 的分支需要满足后端条件，包括同一 tenant、直接父子关系、计算处于运行状态，以及 Oggit 启用且日志覆盖所需范围。`ours` 指目标，`theirs` 指源。合并是否已应用以 `merge.status` 为准。

## AI 服务集成

### 加载 MCP 客户端配置

保存配置后，重载 Cursor 窗口，在 **Customize → MCPs** 中确认 `opengauss_branching` 已加载 13 个工具。可先让 Agent 调用 `og_list_branches`，检查 `main` 和其他分支的计算状态。

### 示例

**创建开发分支并执行 SQL。** 让 Agent 调用 `og_create_branch`，从 `main` 创建 `demo_branch`，等待返回 `ready`。

```json
{"parent_branch_name":"main","branch_name":"demo_branch","enable_oggit":true}
```

接着调用 `og_execute_sql`，核对指定分支上的 SQL 返回值。

```json
{"branch_name":"demo_branch","sql":"SELECT %s::text AS branch_label","params":["demo_branch"]}
```

响应中的 `branch_name` 为 `demo_branch`，结果列 `branch_label` 的值也为 `demo_branch`。可再调用 `og_get_branch_relations` 查看它与 `main` 的父子关系。

**比较并合并分支变更。** 开发分支产生变更后，先调用 `og_diff_branches` 查看差异，再按需要调用 `og_merge_branches`，例如使用以下参数提交手工合并。

```json
{"source_branch_name":"demo_branch","target_branch_name":"main","strategy":"manual"}
```

若返回 `merge.status=blocked`，从响应中读取 `merge_id`，用 `og_list_merge_conflicts` 查询冲突。通过 `og_resolve_merge_conflict` 逐项登记决议，再执行 `og_continue_merge`，或用 `og_abort_merge` 结束本次合并。

**恢复到指定时间。** 调用 `og_pitr_branch`，把 `timestamp` 替换为部署可恢复范围内的实际时间。

```json
{"source_branch_name":"main","branch_name":"demo_restore","timestamp":"2026-01-15T10:30:00+08:00"}
```

恢复分支就绪后，可用 `og_execute_sql` 核对数据。SQL 结果中的 `bytea` 值以 `{"encoding":"hex","data":"00ff"}` 形式返回，其中 `data` 是原始字节的十六进制表示。

测试结束时，用 `og_delete_branch` 按需删除临时分支。删除会移除其存储 timeline 和计算资源，有子 timeline 或活动合并时工具会拒绝删除。若调用失败并返回 `cleanup_id`，重试时传入原 `branch_name` 和该 `cleanup_id`，即可恢复同一次清理。清理记录保存在该 Docker 部署目录中，可在 MCP 重启后继续使用。

### 测试验证

从源码根目录加载测试部署的 `mcp.env`，再运行两组端到端脚本。

```bash
set -a
source "$DEPLOY_DIR/mcp.env"
set +a
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"

BRANCH_E2E_LOG="$DEPLOY_DIR/e2e-main.jsonl" .venv/bin/python tests/branching/e2e.py
BRANCH_E2E_LOG="$DEPLOY_DIR/e2e-edges.jsonl" .venv/bin/python tests/branching/e2e_edges.py
```

这两组测试使用真实 stdio MCP 客户端，在专用部署内创建和清理测试分支。主流程应输出 `ALL E2E CHECKS PASSED`，边界测试应输出 `ALL EDGE CHECKS PASSED`。遇到 `outcome_unknown=true` 时，先用分支列表或合并状态查询核对后端结果，再决定是否重试。
