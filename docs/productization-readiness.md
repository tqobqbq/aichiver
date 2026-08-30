# 本地产品化检查

本文定义当前可执行的发布检查，不声称项目已经产品化。规范入口是 `make productize`；
单独运行 `productization-gate` 只检查 execution schema/readiness 与 authoring CLI provider 诊断，不会运行测试、前端构建或
真实 Site-AI 生成。

## 复合检查

在按 `docs/setup-local.md` 配好 `.env.local`、PostgreSQL 和迁移后运行：

```bash
make productize
```

该 target 当前依次覆盖：

- `make test`：Python 测试；
- `make local-readiness`：本地 readiness 诊断；
- `make local-gate`：DB-current/Package 0 execution 硬门与 authoring provider 降级诊断。

任一步非零退出都不能宣称通过。若发布包含 Operator Dashboard，还必须另外运行
`make frontend-build` 和 `make frontend-test`；它们当前没有接入 `make productize`。
需要真实外网、浏览器或目标站点的验证也仍是显式 opt-in integration smoke，不在默认测试中。

## `productization-gate` 的准确范围

`python3 -m aichiver.main productization-gate` 复用一次deep schema/storage采样；只有以下两个 execution 硬门全部为真时才输出
`status: "ready"` 并以 0 退出：

- 当前 schema checker 对 Alembic revision 和受管表结构返回 `ready`；
- `execution_readiness` 为 `ready`，其中包括数据库连接、非占位
  `AICHIVER_SECRET_KEY`、frontier 与 current package routing 状态。

所选 CLI provider 是否在 `PATH` 及其 `--version` 探测结果只进入 `planes.authoring`。
失败时顶层 `degraded: true`，但不阻止 current package 的 execution gate；完整 authoring 发布必须另行运行
`site-ai-agent-preflight` 并取得 `ready`。

gate 输出会经过公共 payload 清理，但仍不得把凭据写入配置、命令行或日志。
`AICHIVER_LLM_CLI_SANDBOX_PROVIDER` 当前只支持未设置或 `none`；其他值 fail closed。

该 gate **不会**：

- 发起真实 LLM 请求或验证 token、quota、模型权限、provider 网络；
- 验证一次 Site-AI 生成能成功；
- 运行 Python、前端或 opt-in integration 测试；
- 启动 HTTP 服务。

因此，仅有 gate 通过不足以替代 `make productize` 和部署所需的真实路径验证。

## 常见阻断

- PostgreSQL 未运行、`AICHIVER_DATABASE_URL` 不可达或迁移未到当前 head；
- `.env.local` 仍使用示例 secret；可运行
  `python3 -m aichiver.main generate-secret-key` 生成值后手动写入 `.env.local`；
- 所选 CLI 不在 `PATH`，或其 `--version` 返回失败；
- current package registry 或 routing state 不可证明。

Provider、authoring process/cgroup、instruction ancestry或direct-input构造问题只降低authoring readiness，不改变execution gate。
正式generation没有自定义Site-AI MCP检查。完整authoring发布必须分别证明provider/CLI、正式应用DSN完整SQL、原packfile、普通
candidate workspace、Git提交/导出和network/proxy真实可用；`productization-gate`的provider版本探测不能替代这些smoke，完整SQL
也不得通过read-only、Apex-scoped或round-local substitute伪造通过。

HTTP `/api/readiness` 另行返回四个 runtime slot：execution、learning、governance、authoring。当前 learning 必须明确为
disabled；这是 API 不持有 live coordinator model 且版本化 policy 当前未激活的准确状态，不表示 learning 机制代码不存在。
governance reconciler 可以独立 degraded；authoring unavailable 只关闭 generation。`productization-gate` 的
`planes` 输出仍只表达它实际检查的 execution 硬门和 authoring provider 诊断，不能冒充四平面 runtime lifecycle 快照。

`make productize` 当前也不提供主线二效果验收：真实 train/validation/frozen-test 数据、F0、sealed replay、Gate A–E、
calibration/throughput/cost 与真实 PostgreSQL feedback/scheduler 证据必须另行取得。`/api/topic-review/status` 只读 durable
policy/checkpoint/sweep facts，不访问 live coordinator；missing 或 unavailable 不能解释为 0 或 pass。

即使本地 gate 通过，也不能据此声称 trusted package runtime 已完成生产证明。disposable worker result/reap、root
connection cleanup、真实 PostgreSQL 并发、COMMIT acknowledgment loss、frontier/periodic recovery 和 frontend revision
currentness 都需要各自的 integration/readiness 证据。worker 是 fully trusted process，readiness 不应虚构权限或网络隔离门。

使用 `.env.local`，不要创建 `.env`；后者会被 `pydantic-settings` 自动加载并污染测试契约。
数据库初始化、schema drift 检查和启动命令不在本文重复，统一见
`docs/setup-local.md`。

## 不使用 GitHub Actions

owner 明确禁止 `.github/workflows/*.yml`。发布证据只通过上述本机 Make/CLI 命令产生；
`tests/unit/api/test_deployment_assets.py` 会检查仓库没有 GitHub Actions workflow。
