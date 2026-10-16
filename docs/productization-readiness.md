# 本地产品化检查

本文定义当前可执行的发布检查，不声称项目已经产品化。环境准备见[本地启动](setup-local.md)，已记录的验证证据见
[当前状态与债务](current-state-and-architecture-debt.md)。检查不发起付费真实模型调用。

## 复合检查

配置 `.env.local`、PostgreSQL、fresh migration 与 bootstrap，并启动单 worker `serve` 后运行：

```bash
make productize
```

该 target 包含：

- `make test`：默认 Python 测试集；
- `make local-readiness`：经 HTTP 读取正在运行服务的 readiness；
- `make local-gate`：统一离线诊断入口，覆盖 deep schema/storage/execution 与 no-model authoring preflight。

任一步非零退出都不能宣称通过。前端和 PostgreSQL integration 是独立检查：

```bash
make frontend-test
make frontend-build
make test-integration
```

Integration 需要显式设置 `AICHIVER_TEST_POSTGRES_URL`。目标站点、浏览器和真实 provider 路径的 smoke 仍需单独取得证据，
不能从默认测试或版本探测推出成功。

## Productization gate 的范围

`python3 -m aichiver.main productization-gate` 直接采样数据库和 storage，复用一次 deep schema 检查结果。
只有 schema 与 execution readiness 两个硬门都通过，才返回 `status: "ready"` 并以 0 退出。

Execution 检查包括：

- 当前 Alembic revision 与受管 schema；
- 空 Artifact bootstrap 和 packfile 深度完整性检查；
- frontier identity/state 一致性（URL 与 state 的全表盘点，只在 gate 的 deep 检查中执行）；
- Package 0 存在且已启用。“active 非零 package 必有 current commit、Package 0 没有 commit”由 writer 在 package
  行锁下维护，source 解析、package render、console、frontend 等消费者读到违例时各自 fail closed；readiness 不另行探测。

Authoring 平面运行基础 no-model preflight：`codex` 在 PATH 上、授权 cgroup 可以创建并清理、run root
在仓库之外。检查使用一次性 cgroup，可与 serve 并行运行。失败时顶层 `degraded: true`，但不阻止已发布 package 执行；
本机 Codex 的 auth、provider 与 settings 不在检查范围内，一次真实生成仍需单独 smoke。

`configuration` 段按服务启动时的同一解析规则读取 topic profile 与 learning policy。服务遇到这两个文件无效时只降级
（关闭关键词特性或按 disabled 运行 learning），因此无效时同样只置 `degraded: true`，`errors` 逐项给出出错字段。
服务组装 authoring 时还要求 topic profile 可用；缺失或无效会令服务的 authoring preflight 不就绪。
`AICHIVER_*` 环境配置本身在 `Settings` 构造时校验，无效时命令直接失败。

不限定 CLI 版本。authoring 直接运行本机 `codex exec`，sandbox、web search 等能力由本机 `~/.codex` 配置决定。

Gate 不启动 HTTP 服务，不执行测试或前端构建，也不验证 provider token、quota、模型质量或一次真实生成。
它的 `planes.execution/authoring` 是本次诊断结果，不能当作 Runtime 生命周期槽。

## 服务状态与排障

`/api/readiness` 同时返回轻量 execution 检查、唯一 AppResources 的 runtime 状态和 authoring preflight。
轻量检查只做主键读取和 revision 核对，不扫描大表；返回 `not_ready` 时 `readiness-snapshot` 以 1 退出。
AppResources 统一拥有 PackageRuntime、resident coordinator 和 learning；authoring preflight 失败只停用生成能力。
Learning 当前 policy 为 `mode: disabled`，模型不可用必须显示 unavailable，不能解释为分数 0。

常见阻断包括 PostgreSQL 不可达、schema 未到 head、bootstrap/packfile 不完整、Package 0 未启用、
CLI 不可用或 authoring cgroup 配置不满足要求。Package 0 的 revision 固定为 `deployment`，无需配置或源码摘要。

只使用 `.env.local`，不创建会被 settings 自动加载的 `.env`。初始化和 reset 必须在 serve 停止时执行；在线命令统一走
同一服务的 HTTP API。具体命令和 origin 配置不在此重复，见[本地启动](setup-local.md)。

## 证据边界

每次发布应针对待发布工作树验证 Cell 的 FIFO、跨 package 并行、软 LRU、共享 drain、整个 Cell 的 hard cancel、连接清理，
以及 package COMMIT 与调用处结算之间的崩溃、PostgreSQL 并发、activation 提交确认丢失和 frontend currentness。
`cell_target` 是空闲回收软目标，不是进程数或 RSS 硬上限；受信进程也不是 hostile-code 权限隔离。

主线二真实 train/validation/frozen-test 数据、F0、sealed replay、Gate A–E、calibration、throughput 和 cost 均需另行评估。
`/api/topic-review/status` 投影服务已加载 policy 与持久 checkpoint/sweep，不能用缺失数据、机制测试或实时内存计数代替 rollout 证据。
真实 authoring 必须使用正式数据库完整 SQL、原 packfile、普通 candidate、Git、direct network 和规定的模型工具，
不能以只读或 round-local substitute 充当正式路径。

## 不使用 GitHub Actions

Owner 明确禁止 `.github/workflows/*.yml`。发布证据由本机 Make/CLI 命令产生；
`tests/unit/api/test_deployment_assets.py` 检查仓库没有 GitHub Actions workflow。
