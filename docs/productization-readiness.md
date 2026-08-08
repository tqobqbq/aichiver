# 本地产品化检查

本文定义当前可执行的发布检查，不声称项目已经产品化。规范入口是 `make productize`；
单独运行 `productization-gate` 只检查运行环境和数据库，不会运行测试或真实 Site-AI 生成。

## 复合检查

在按 `docs/setup-local.md` 配好 `.env.local`、PostgreSQL 和迁移后运行：

```bash
make productize
```

该 target 当前依次覆盖：

- `make test`：Python 测试；
- `make local-readiness`：本地 readiness 诊断；
- `make local-gate`：schema、运行时 readiness 和 CLI provider gate。

任一步非零退出都不能宣称通过。若发布包含 Operator Dashboard，还必须另外运行
`make frontend-build` 和 `make frontend-test`；它们当前没有接入 `make productize`。
需要真实外网、浏览器或目标站点的验证也仍是显式 opt-in integration smoke，不在默认测试中。

## `productization-gate` 的准确范围

`python3 -m webarchiver.main productization-gate` 只有以下四个布尔门全部为真时才输出
`status: "ready"` 并以 0 退出：

- 所选 CLI provider 二进制在 `PATH`；默认 `codex`，显式选择 `claude` 时检查 `claude`；
- 该二进制的 `--version` 探测成功且有输出；
- 当前 schema checker 对 Alembic revision 和受管表结构返回 `ready`；
- readiness summary 为 `ready`，其中包括数据库连接、非占位
  `WEBARCHIVER_SECRET_KEY`、受支持的 CLI outer sandbox 配置和治理状态。

gate 输出会经过公共 payload 清理，但仍不得把凭据写入配置、命令行或日志。
`WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER` 当前只支持未设置或 `none`；其他值 fail closed。

该 gate **不会**：

- 发起真实 LLM 请求或验证 token、quota、模型权限、provider 网络；
- 验证一次 Site-AI 生成能成功；
- 运行 Python、前端或 opt-in integration 测试；
- 启动 HTTP 服务。

因此，仅有 gate 通过不足以替代 `make productize` 和部署所需的真实路径验证。

## 常见阻断

- PostgreSQL 未运行、`WEBARCHIVER_DATABASE_URL` 不可达或迁移未到当前 head；
- `.env.local` 仍使用示例 secret；可运行
  `python3 -m webarchiver.main generate-secret-key` 生成值后手动写入 `.env.local`；
- 所选 CLI 不在 `PATH`，或其 `--version` 返回失败；
- 存在 waiting apex、updating package、unfinished recovery job，或 accepted ref/runtime snapshot 不可证明；
- outer sandbox provider 不是 `none`。

即使本地 gate 通过，也不能据此声称 Linux package execution boundary 已在生产主机证明。delegated cgroup
v2、bubblewrap、独立 runtime identity、只读 mount、scratch quota、每 invocation 新物理 DB connection
关闭且 backend 消失，以及 crash recovery 需要各自的真实 integration/readiness 证据；缺少时 Site-AI
execution 必须 fail closed。

使用 `.env.local`，不要创建 `.env`；后者会被 `pydantic-settings` 自动加载并污染测试契约。
数据库初始化、schema drift 检查和启动命令不在本文重复，统一见
`docs/setup-local.md`。

## 不使用 GitHub Actions

owner 明确禁止 `.github/workflows/*.yml`。发布证据只通过上述本机 Make/CLI 命令产生；
`tests/unit/test_deployment_assets.py` 会检查仓库没有 GitHub Actions workflow。
