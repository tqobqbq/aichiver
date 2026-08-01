# G2 WebKB Benchmark

本基准用 CMU WebKB ILP 1998 四校语料验证 G2 中具备公共 gold 的页面评分、链接评分、术语挖掘和固定预算 frontier replay。入口是 `scripts/benchmark_g2_webkb.py`；下载完成后不使用网络、数据库、浏览器或 LLM。

当前 benchmark profile 是 `g2-webkb-visible-dom-frontier-v2`（profile 名称保留）。链接相关性只读取静态结构型 DOM 抽取的 anchor、neighborhood 文本、有限 DOM region proxy 和来源页分数；`head/script/style/noscript/template` 不贡献页面文本，不判断 CSS、`hidden`、`aria-hidden` 或 computed style，带这些属性的 `<a>` 正常参与抽取。URL、host/domain、path/query、同域状态、document title、aria 属性值不进入链接特征；术语挖掘也不读取 host 证据。

## 数据与复现

官方抽取结果包含 Cornell、Texas、Washington、Wisconsin 的 4,167 个页面和 10,934 条 `link-to` 关系，并为关系提供 anchor/neighborhood context。原始数据和 JSON 报告放在 gitignored 的 `.artifacts/g2-benchmark/`。

CMU 原地址不稳定时可使用 Internet Archive 固定快照：

```bash
mkdir -p .artifacts/g2-benchmark/webkb/ilp-data
curl -fL --retry 3 \
  'https://web.archive.org/web/20190617204832id_/http://www.cs.cmu.edu/~WebKB/ilp-data.tar' \
  -o .artifacts/g2-benchmark/webkb/ilp-data.tar
tar -xf .artifacts/g2-benchmark/webkb/ilp-data.tar \
  -C .artifacts/g2-benchmark/webkb/ilp-data

python3 scripts/benchmark_g2_webkb.py \
  --webkb-root .artifacts/g2-benchmark/webkb/ilp-data \
  --output .artifacts/g2-benchmark/webkb-report.json \
  --baseline-output .artifacts/g2-benchmark/webkb-baseline.json
```

`--topic`、`--fold` 和 `--budget` 均可重复；`--max-pages` 用于 deterministic smoke；只有需要逐页审计时才加 `--include-rows`。默认 topics 为 `course/faculty/student`，默认 budgets 为 `5/10/25/50/100/200`。

## Gold 与泄漏控制

- 页面 gold 来自 `page-text/<label>/<university>/` 目录；HTTP MIME header 在评分和术语挖掘前移除。
- 已知目标的链接 gold 来自目标页面目录标签；未知目标只计覆盖缺口，不进入 supervised metrics。
- anchor/neighborhood 分别来自 `anchor-text/` 和 `neighborhood-text/`。WebKB 没有现代 DOM region 标注，region 仅由 tag 推断。
- `page-classes.sans-*` 是历史模型预测，不读取为 gold。
- 每个 fold 留出一所大学；topic profile 在评测前固定，不从 held-out 标签学习。
- 重复 source-target 边只保留首条参与 supervised ranking，并单独报告重复数。

## 输出口径

| 任务 | 主要输出 | 固定口径 |
|---|---|---|
| page scorer | ROC-AUC、AP、Brier、ECE、P/R/F1、failure slices | 主阈值 70 |
| link scorer | 分类、ranking@K、MRR、context coverage、unknown-target rate、ablations | 主阈值 60；admission 另报 floor 20 / threshold 60 |
| term mining | held-out occurrence-lift P@K、lift、频次与失败项 | 仅是人工术语审批的 proxy |
| frontier replay | harvest curve/AUC、Recall@K、cost/positive、frontier exhaustion | 每次 fetch 视为单位成本 |

replay 的策略名是稳定语义：

- `sweep_admission`：当前实现的离线代理。先做 hard filter；强分候选按分数进入；概率带按 source 做确定性 shuffle/draw，并受每页成功配额限制；随后 FIFO。
- `sweep_fifo`：只做 hard filter 的发现顺序 FIFO，用来隔离 relevance admission 的影响。
- `score_priority`：cold-start 规则分 best-first 反事实，不代表当前持久 sweep scheduler。
- `random`：hard-filtered 随机对照。

具体 floor、threshold、概率配额和空模型值从当前 `config/url-filter-policy.json` 与代码写入报告，不能把某次评测参数抄成长期产品常量。

## 当前结果状态

旧文档中的 course/faculty/student 数值生成于 visible-DOM-only/no-host 契约之前，已经失效，不能作为当前 profile 的 baseline。当前工作区也没有对应 JSON artifact 可复核，因此本文不转录这些历史数值。

发布任何新结论前，应使用上述命令重跑，并同时记录：报告的 `profile`、dataset fingerprint、runtime policy、topics、folds、budgets 和代码版本。JSON 报告是数值来源；本文只保留稳定方法与经复核的结论。

## 局限

- WebKB 的 `link-to` 不是完整网页出链 gold，DOM region 也只是旧语料上的 tag proxy。
- replay 只在 held-out university 内抓取；跨校边只计机会缺口。它不模拟真实字节、延迟、render 成本、失败、domain health 或持久 FTRL 状态。
- fast lane 和 pending latency 缺少公共 gold，明确不模拟。
- 三个按图结构选择的 seed 只构成 cold-start proxy，不代表 operator-curated seed。
- 术语 occurrence lift 不等于人工接受；公共静态语料也不能替代项目自有 time-split crawl replay。
