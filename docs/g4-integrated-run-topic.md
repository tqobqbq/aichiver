# G4：`webarchiver run-topic`

`run-topic` 是本机批处理入口，按顺序执行 seed、有限 frontier loop 和可选 Site-AI 生成。它不是 daemon，也不保存逐轮运行日志。

## 前置检查

```bash
make local-migrate
make local-bootstrap
make local-schema-drift-check
```

schema check 必须显示 `expected_revision=0106_unix_json_times` 且 `status=ready`。配置来源和重建警告见 `docs/setup-local.md`。

## 使用

```bash
python3 -m webarchiver.main run-topic \
  --max-iterations 80 \
  --max-seconds 1200
```

等价 Make 入口：

```bash
make local-run-topic ARGS="--max-iterations 80 --max-seconds 1200"
```

常用开关：

- `--reset`：seed 前重置 `get_urls` 的评分、抑制和 attempt 摘要；不删除 URL、capture 或 Artifact。
- `--no-seed`：跳过 topic profile 的 seed capture。
- `--no-extractor`：跳过最后的 Site-AI generation。
- `--extractor-top-apex N`：限制 generation 阶段检查的 apex 数。
- `--extractor-min-captures N`：只让累计成功/失败 capture 数不少于 N 的 apex 进入 generation 候选；默认值见 CLI help。
- `--max-iterations` / `--max-seconds`：只限制本次 frontier phase。单线程循环中，一次返回的 frontier outcome 和一次实际派发的 active-plan slice 都各计一个 iteration；空轮询不计数。

## 三个阶段

### 1. Seed

从 `config/topic-profile.json` 读取 `seed_urls`，逐个调用 `ArchiveService.capture_url()` 并提交。HTML 发现候选通过静态结构型 DOM 文本/结构规则、FTRL 和概率带准入，批量写入 `get_urls`；完整文本边界见 `docs/candidate-discovery-learning1.md`。

### 2. Frontier loop

`archive_service.run_next_frontier()` 使用 `SweepFrontier`：

- fast-feedback lane 优先；普通项按 `get_urls.id` sweep。
- `topic_score` 只控制发现准入，不改变 sweep 顺序。
- 成功/失败事实攒批写回，并与完成水位同事务推进。
- 达到时间/迭代上限或当前队列耗尽时结束。
- 结束前 flush frontier；模型有更新时，同时保存 WAFT 权重和 checkpoint 匹配的 `<WAFT 路径>.calibration.json`。

本阶段也可以执行到期 active plans。主动 plan 的持久化、gateway 和限速语义见 `docs/script-runtime.md`。

### 3. Site-AI generation

除非设置 `--no-extractor`，命令按 `coalesce(success_count, 0) + coalesce(failure_count, 0)` 降序、apex id 升序选择前 N 个未删除 apex，逐个调用 `SiteAiCrawlerGenerationService.maybe_generate_for_apex_id()`。生成结果仍需经过 draft validation、trial 和人工审核；运行 `run-topic` 不等于自动晋升 package。

生成期脚本/codec/router 先写仓库外 draft/review 区；审核晋升后才更新 `apex_domains.route_script_id`。`script_id=0` 是合法默认 package，不是“未生成”哨兵。

## 输出与失败

最终 JSON 包含 topic、总耗时、各 phase 结果和当前 `get_urls`、fetched URL、GET capture、crawler script 计数。它是当次观测输出，不是持久审计表。

- 单个 seed 异常会终止命令。
- generation 按 apex 捕获异常并在结果中记录有界错误，继续下一个 apex。
- generation 返回 `refused` 是受支持的结果状态，不等同于抛出异常。
- frontier 的 durable outcome 只有在 capture/replay/Artifact settlement 通过后才能推进完成水位。
- Site-AI trial 成功不等于 public durable capture。

本机 seed + frontier smoke 位于 `tests/integration/test_frontier_local_crawl_smoke.py::test_run_topic_local_smoke_runs_seed_and_frontier_loop`。真实 LLM 和第三方站点不属于默认测试。
