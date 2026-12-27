# 惠购与 Future AGI Standalone

## 部署边界

生产 ECS（100.70.85.67，2 GB RAM，Python 3.12）只运行惠购。**禁止在这台 ECS 安装 Docker 或部署 Standalone**。保持根目录配置 `HG_FI_ROLE=edge`、`HG_FI_MODE=off` 和 `HG_FI_AGENTCC_ENABLED=false`。如需本地采样，可单独改用 `jsonl`，并限制私有目录的访问和保留时间。

在独立工作站准备 Git、Windows PowerShell 5.1 或 PowerShell 7，以及运行 Linux 容器的本地 Docker。给 Docker 至少 4096 MiB RAM。使用支持 `!override` 的 Docker Compose v2.24.4 或更新版本，避开 v2.25.0。只运行默认三服务。所有宿主机端口仅监听 `127.0.0.1`，惠购继续独占宿主机 8000。

| 功能 | 工作站端口 | 容器端口 |
| --- | ---: | ---: |
| 平台 API | 18000 | 8000 |
| 操作界面 | 13000 | 3000 |
| OTLP HTTP | 4318 | 4318 |
| OTLP gRPC | 4317 | 4317 |
| AgentCC | 8090 | 8080 |
| MinIO | 9005 | 9005 |
| PostgreSQL、ClickHouse | 不发布 | 仅内部网络 |

## 首次启动

以下命令从惠购仓库根目录运行。先做只读检查。端口已占用时只读模式会给出警告，启动模式会停止。

```powershell
$kit = (Resolve-Path .\deploy\future-agi).Path
& "$kit\up.ps1" -ValidateOnly
$lock = Get-Content "$kit\version.lock.json" -Raw | ConvertFrom-Json
$source = Join-Path $HOME "future-agi-$($lock.tag)"
git clone --depth 1 --branch $lock.tag $lock.repository $source
if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
$upstream = Join-Path $source $lock.compose_file
& "$kit\up.ps1" -UpstreamCompose $upstream -Pull -HealthTimeoutSec 900
```

保留完整的上游检出目录，Compose 需要其中的挂载文件。使用专用、干净的终端和本地 Docker 上下文。脚本会验证锁定版本的 Compose SHA-256（统一为 LF）、镜像名称和实际端口。如果镜像的 `digest` 为 `null`，仅校验镜像名和标签。需要固定不可变镜像时，在审核仓库摘要后填入各自的 `sha256:…` 值并使用 `-Pull`。

脚本只在正常启动时为 `deploy/future-agi/.env` 中的空密钥生成随机值。已有值会保留。请在首次启动后限制文件权限并加密备份，丢失数据库密码或集成加密密钥会影响已有数据。不要将它提交、复制到 ECS 或与惠购根目录的 `.env` 混用。需要改端口时，在首次启动前将同目录的 `.env.example` 复制成 `.env` 并修改对应变量。端口须互异且不得为 8000。

首次迁移可能超过默认 90 秒。超时后容器和卷会保留，可先检查 `docker compose -p huigou-future-agi ps` 和 `http://127.0.0.1:18000/health/`。避免对外分享原始日志或解析后的 Compose 配置。

## 验收

在工作站打开 `http://127.0.0.1:13000` 完成初始化。在平台创建测试项目的双密钥，通过安全的环境变量注入 `FI_API_KEY` 和 `FI_SECRET_KEY`。如项目名称不同，同步设置 `FI_PROJECT_NAME`。体检脚本读取当前进程环境变量。它会提交一个无用户数据的合成跨度，检查匿名写入是否返回 401 或 403，并在指定回读时核对实际 trace ID。执行以下命令需要惠购 Python 运行时。

```powershell
$env:FI_BASE_URL = 'http://127.0.0.1:18000'
$env:FI_TRACES_URL = 'http://127.0.0.1:4318/v1/traces'
python -B scripts/fi_doctor.py --profile standalone --canary --require-readback
python -B scripts/fi_doctor.py --profile ecs --offline --assert-no-optional-deps
python -B scripts/fi_doctor.py --profile ecs --offline --benchmark --concurrency 20 --turns 200
python -B -m unittest scripts.test_fi_observe scripts.test_fi_gateway
```

基准分别运行 `off` 与全采样 `jsonl`，独立使用临时审计库和临时采样目录。每组执行指定轮数，首包从请求开始计至首条 `text_delta`。顶层 RSS 差值为两组进程内存增量之差。离线流程不使用远程生成、向量或精排服务。

如需工作站联调，在惠购的工作站进程设置 `HG_FI_ROLE=workbench` 和 `HG_FI_MODE=http_json`。AgentCC 单独启用。先在网关配置模型供应商并创建受限虚拟密钥，再设置 `AGENTCC_BASE_URL=http://127.0.0.1:8090/v1`、`AGENTCC_API_KEY`、`HG_FI_AGENTCC_MODEL` 和 `HG_FI_AGENTCC_ENABLED=true`，重启惠购。不得使用内部管理令牌。仅符合条件的纯文本请求会在主节点和 vLLM 均不可用时进入 AgentCC。跨主机接入须使用受控 HTTPS 入口，不要对公网开放工作站端口。

## 回滚与停机

在惠购进程的启动环境执行以下命令并重启该进程，即可关闭观测、控制面和 AgentCC。

```powershell
$env:HG_FI_MODE = 'off'
$env:HG_FI_AGENTCC_ENABLED = $env:HG_FI_ADMIN_ENABLED = $env:HG_FI_PUSH_ENABLED = $env:HG_FI_REMOTE_JUDGE = 'false'
```

仅停止工作站服务时，复用启动步骤中的路径变量。此命令保留容器、密钥和数据卷，下一次运行启动脚本即可恢复。

```powershell
docker compose --env-file "$kit\.env" -p huigou-future-agi -f $upstream -f "$kit\compose.override.yaml" stop
if ($LASTEXITCODE -ne 0) { throw 'Stop failed' }
```
