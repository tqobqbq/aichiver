# G4：通过 serve 执行 `run-topic`

`aichiver run-topic` 把一次有时间和迭代上限的主题工作请求发送给 `POST /api/operator/topic/run`。
唯一的长期 `serve` 负责 seed、frontier/periodic 调度和自动 authoring；CLI 编码参数、打印响应并映射退出码。

## 启动与调用

先按[本地部署指南](setup-local.md)完成依赖、环境和 fresh database 初始化：

```bash
rtk proxy make local-migrate
rtk proxy make local-bootstrap
rtk proxy make local-gate
rtk proxy make local-serve
```

`local-serve` 在当前终端运行。它先取得 deployment 的 coordinator leadership，再创建唯一 `AppResources`、
`PackageRuntime` 和 resident coordinator。正式运行只有一个 Uvicorn worker；第二个 serve 无法取得同一 leadership。

`AICHIVER_BACKGROUND_CRAWL_ENABLED` 默认 `true`，持续调度 frontier 和 periodic task。
在启动前设为 `false` 可按需手动执行：服务保留同一个资源 owner、Runtime、runner 和 Operator API，
仅停止后台抓取调度；独立 workflow 线程继续推进已有生成、修复和发布任务。
设置变更需重启服务，状态中的 `background_crawl_enabled=false`、`running=false` 表示有意关闭后台抓取。
显式 Operator 调用仍能触发 authoring policy；sweep 间隔只控制轮次节奏，不能用作暂停开关。

在另一个终端调用已启动的服务：

```bash
rtk proxy make local-run-topic ARGS="--max-seconds 600 --max-iterations 100"
```

Makefile 从 `.env.local` 加载部署配置。`AICHIVER_APP_ORIGIN` 必须是服务的应用 origin；认证沿用
`AICHIVER_OPERATOR_AUTHORIZATION` 和统一 Operator API。
CLI 不获取另一份 leadership，也不创建 Runtime、Cell 或常驻 coordinator。
参数以 `rtk proxy python3 -m aichiver.main run-topic --help` 为准。

| 参数 | 作用 |
|---|---|
| `--max-seconds` | 服务端总时间预算，默认 600 秒，包含等待 control lock 的时间 |
| `--max-iterations` | frontier 返回结果和已执行 periodic task 合计次数上限，默认 100；不是成功抓取页数 |
| `--no-seed` | 使用已有 URL/Capture，跳过 seed |
| `--reset` | seed 前重置分数、suppression、processing attempt/success/error 与 sweep；保留 URL/Capture、fetch facts、one-hop score 和 completed count，不能与 `--no-seed` 同用 |

## 同一 owner 内的执行

Operator action 与 resident coordinator 复用一个 control lock。请求持锁期间 resident 暂停新一轮 frontier/periodic 调度，
请求完成或失败后恢复；独立的 authoring workflow 线程仍可处理队列。应用中始终只有同一个 Runtime 和一条 frontier deque。

本次 Operator 调用依次执行可选 seed、有界 frontier/periodic 调度、处理本次触发的自动 authoring job；
独立 workflow 线程可能使 authoring 与抓取并发。
Seed 使用当前包的 Router `process_url(request, analyze=True)`，通过唯一 `CaptureWriter` 建立普通 URL/Capture/Artifact 事实。
`archive-url` 对应 `POST /api/archive/captures`；`seed-topic` 和 `periodic-run` 同样调用各自的窄 Operator endpoint。

Frontier 按 ID 扫描把普通项放到 deque 尾部，fast-feedback 项放到头部；topic score 用于准入，不能重新排序已经准入的 URL。
默认完整 helper 每次调用至多选择一个 fast URL，建议每页只调用一次；概率必须小于 1。
关闭 Learning/训练也共用 fast 抓取路径，仅训练开启时消费 X/Y，见[默认接口](learning-link-value-and-adaptive-frontier-design.md#51-一个高层默认接口)。队列、提交和失败语义见
[Frontier 文档](g2-topic-frontier-loop.md)与[Runtime 合同](site-ai-package-runtime-contract.md)。

## Authoring 与审核

是否自动创建 job 由当前 authoring policy 和 apex 计数决定。普通工作流运行真实 Discovery，即使可复用 catalog 为空；
显式 repair 直接针对已知 package。

```text
generating → exact candidate commit → validating → awaiting_review
人工接受 → publishing → lifecycle.prepare + 原子 activation → succeeded
```

Validation 在一次性 Cell 中真实导入固定入口，执行 `prepare()`、`trial()`，随后回滚 root transaction。
它失败时可以把反馈交回 authoring，或结束为 `failed`。服务存活期间，更新已有 package 持续持有同一
`runtime.drain(package_id)` 直到工作流终态（包括失败）。旧 Cell 先完成已接受调用（含排队）并退役；更新期间不能冷启动旧代码。
关停释放进程内 drain；持久 inactive 状态仍阻止更新中的旧代码冷启动。

`run-topic` 不代替人工审核。响应里的 `awaiting_review` 不意味着已接受、已执行正式 prepare 或 package 已上线。
Package 0 是默认 current package；工作流状态和共享 GLOBAL_NOTES 审核各自独立。

## 响应与故障

成功响应包含 `topic`、`elapsed_seconds`、`phases` 和 `totals`。`phases` 记录本次 seed/crawl/authoring 结果；
`totals` 是查询时全库 URL、曾成功 processing 的 URL 和 GET Capture 数量，不是本次增量。
达到边界后停止本次有界调度；尚未结束的 job 应通过 Site-AI API/控制台查询。

CLI 不自动重试写请求。连接中断或响应丢失时，先核对服务端状态，再决定是否提交另一个请求。
单次网页失败、validation 失败与 Operator/数据库故障按各自层处理，不能把收到 HTTP 响应等同于所有阶段成功。

Package 普通调用的正常返回（包括 `completed`、`skipped`、`deferred`）提交其事务，异常回滚；后续 frontier 主流程使用自己的事务。
真实站点和模型实验另按[实验操作计划](site-ai-authoring-cli-progressive-disclosure-plan.md)执行，本次重构测试不代表已完成这些实验。
