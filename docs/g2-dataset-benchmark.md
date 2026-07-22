# 主线二通用数据集验证报告

日期：2026-07-14

## 口径

主线二按可对外验收的端到端能力分为 12 项；若把 link feature、domain
gate、dedup/upsert、fast lane、pending、reward 与 FTRL 等实现边界分别拆开，
则是 16 个子功能。本文固定使用 12 项口径，避免按文件数量或历史设计重复计数。

三个可复现的公共数据集已经进入本轮正式测试：

- WHATWG Web Platform Tests `urltestdata.json`：891 个 URL parser/serializer 案例；
- Dragnet corrected corpus：1,381 个原始 HTML 与 useful-text gold；
- CMU WebKB ILP：4,167 个带目录标签的页面、10,934 条 `link-to` 关系及
  anchor/neighborhood context，按 Cornell/Texas/Washington/Wisconsin 四校留一验证。

WebKB 原站不可稳定访问时，数据通过本机 `http://127.0.0.1:20171` 代理从
Internet Archive 获取。第三方数据和完整 JSON 报告位于 `.artifacts/g2-benchmark/`，
不提交到 git。

## 功能与数据集覆盖

| # | 可验收能力 | 通用数据集 | 本轮结论 |
|---|---|---|---|
| 1 | topic profile / seed | 无公认 gold | 仅 JSON/config 单测；语义正确性仍需任务方定义。 |
| 2 | HTML/网络候选抽链与上下文 | WebKB 可作 in-corpus 代理 | 只读对照中，`normalize_url` 层 edge P/R=`0.877/0.840`，canonical 层 `0.869/0.913`；WebKB `link-to` 不是完整网页边标注，且只能近似覆盖可见 neighborhood 与 DOM region。 |
| 3 | URL normalize、安全硬门、canonical identity、domain gate | WPT 直接覆盖 parser/serializer，业务安全策略仅部分覆盖 | 正式 WPT benchmark 已跑；domain health/robots 状态仍靠 fixture。 |
| 4 | 链接特征与 topic/discovery score（规则 + FTRL 输入） | WebKB 页面标签、anchor、neighborhood、link graph | 正式四校留一 link scorer benchmark 已跑。 |
| 5 | probability admission、asset 分流、canonical dedup/upsert | WebKB threshold/replay 代理 | relevance admission 可测；asset、数据库冲突和 domain gate 仍靠单测。 |
| 6 | fast-feedback reservoir/lane + pending cache | 无通用 gold | deterministic unit 覆盖容量、选择和消费契约；无真实延迟/队列数据集。 |
| 7 | sweep 轮转、轮次、水位、失败重访、并发礼貌 | WebKB 可测固定预算 harvest 效用 | 效用 replay 已跑；crash/watermark/per-apex correctness 仍靠本地 integration。 |
| 8 | HTML/非 HTML 结果分流与抓取事实 | 无通用 gold | unit/local fixture；公共网页语料不提供项目状态机 gold。 |
| 9 | readable text 与页面质量 | Dragnet useful-text gold | 1,381 页全量 benchmark 已跑；Dragnet 没有负例质量标签。 |
| 10 | page topic score、reward shaping、duplicate/hub credit | WebKB page label + Dragnet probes | page scorer 有直接 gold；reward 只有代数/顺序探针，没有完整 frontier utility gold。 |
| 11 | 在线 FTRL 更新与 WAFT 持久化 | 无通用 gold | 仅 sequential/unit/persistence 测试；公共语料没有本项目行为日志和在线模型状态。 |
| 12 | term mining、profile review、active learning/labels | WebKB held-out occurrence-lift 代理 | 无 host 的正文对比 term-mining 代理已跑；人工术语接受、review API 与标签工作流仍靠 fixture。 |

补充数据集如 BEIR/MIRACL、Inspec/SemEval/KP20k、Common Crawl/ClueWeb/TREC
可以扩展主题检索、关键词和网页规模测试，但都缺少完整的 crawl link utility、
准入概率、fast-lane、在线 reward 或 sweep 水位 gold，不能替代项目自有 time-split replay。

## WPT URL 结果

最终报告：`.artifacts/g2-benchmark/url-wpt-after-numeric-host-fix.json`。
正式评分范围是 514 个 HTTP(S) scope 案例；WPT 合法但被 credentials/local-address
等产品安全策略拒绝的案例单独计为 policy rejection，不与 parser mismatch 混合。

| 指标 | 初始 | host 修复后 | 数值 host 修复后 |
|---|---:|---:|---:|
| acceptance accuracy | 0.650 | 0.804 | 0.829 |
| precision | - | 0.906 | 1.000 |
| recall | - | 0.660 | 0.644 |
| F1 | 0.663 | 0.764 | 0.783 |
| balanced accuracy | - | 0.798 | 0.822 |
| WPT failure false-accept | 41.20% | 6.37% | 0.00% |
| parser normalization exact | 0.608 | 0.646 | 0.663 |
| canonical exact | 0.630 | 0.691 | 0.707 |

最终 confusion matrix 为 TP/FN/FP/TN=`159/88/0/267`。hostname field exact 已到
`0.962`，剩余最大缺口转为 pathname field exact `0.761`，尤其是反斜杠、
dot-segment、空格和 WHATWG relative/path serialization。88 个 false negative 中有相当
部分是有意的 credentials/local/reserved 安全拒绝，因此 recall 不能单独作为产品目标。

本轮据此修复：percent-decode/IDNA、IPv4/IPv6、非法 host 字符、IPv6 bracket、
十进制/八进制/十六进制数值 IPv4、32 位 overflow，以及非标准本地地址编码绕过。

## Dragnet 正文与质量结果

最终报告：`.artifacts/g2-benchmark/readable-text-full-after-fix.json`。

| 指标 | 结果 |
|---|---:|
| 页面数 | 1,381 |
| pooled token P/R/F1 | 0.489 / 0.749 / 0.592 |
| macro token F1 | 0.605 |
| pooled character P/R/F1 | 0.478 / 0.821 / 0.604 |
| article+comments token F1（诊断） | 0.540 |
| ROUGE-L F1 macro | 0.608 |
| sequence similarity macro | 0.554 |
| raw HTML fallback | 0.00% |
| readable 正例覆盖率 | 99.49% |
| surrogate-escaped encoding handling | 0.80%（11 页，全部 byte-preserving） |
| replacement retry | 0 页 |
| 吞吐 | 80.0 pages/s；5.70 MB/s |
| quality/reward probes | 全部通过 |

长度切片清楚显示主要瓶颈不是整体 recall，而是短页 boilerplate 泄漏：

| gold token 长度 | 页面数 | token P/R/F1 | noise token rate |
|---|---:|---:|---:|
| `<50` | 54 | 0.049 / 0.975 / 0.093 | 0.885 |
| `50-199` | 311 | 0.203 / 0.976 / 0.336 | 0.693 |
| `200-799` | 726 | 0.438 / 0.981 / 0.606 | 0.493 |
| `>=800` | 290 | 0.657 / 0.620 / 0.638 | 0.304 |

本轮修复了两个可直接证明的错误：无可读节点时不再回退原始 HTML；`html/body/main/article`
上的 `sidebar/comments` 等布局 class 不再抑制整棵正文子树。下一步需要 block-density、
重复导航/推荐/form suppression 和长页边界 recall，而不是继续堆 class-name 黑名单。

## WebKB 结果

最终报告：`.artifacts/g2-benchmark/webkb-report.json`。页面主阈值为 70，链接主阈值
为 60；以下均为四校 leave-one-university-out fold mean。

### 页面和链接评分

| topic | page P/R/F1 | page AUROC / AP | link P/R/F1 | link AUROC / AP | link nDCG@10 / MRR |
|---|---:|---:|---:|---:|---:|
| course | 0.301 / 0.597 / 0.398 | 0.856 / 0.287 | 0.103 / 0.059 / 0.073 | 0.768 / 0.185 | 0.065 / 0.129 |
| faculty | 0.272 / 0.206 / 0.229 | 0.888 / 0.268 | 0.460 / 0.067 / 0.112 | 0.762 / 0.312 | 0.308 / 0.377 |
| student | 0.084 / 0.052 / 0.064 | 0.620 / 0.173 | 0.000 / 0.000 / 0.000 | 0.553 / 0.169 | 0.000 / 0.017 |

page AUROC 明显高于生产阈值 F1，说明 course/faculty 仍有排序信号，但阈值和校准很差；
student 接近失效。link scorer 在 60 分门槛下 recall 极低，student 的 floor-20 recall
也只有约 `0.025`，不是简单调高/调低一个阈值就能解决。

### 词条挖掘

| topic | held-out occurrence-lift P@20 | mean held-out lift |
|---|---:|---:|
| course | 0.988 | 0.331 |
| faculty | 0.988 | 0.311 |
| student | 0.900 | 0.166 |

测试发现并修复了 term mining 的统计口径错误：正语料原来按 occurrence count，背景语料
却按 document frequency 输入同一个 log-odds 公式，导致 `the/and/for/you` 等通用词
进入榜首。统一为 occurrence count 后，course 的代表性前列词变为
`office/course/hours/assignments/exam`。P@20 仍只是 held-out occurrence-lift 代理，
不能代替人工术语审批；student 的 lift 仍弱。

### Frontier replay

`sweep_admission` 是当前 as-built 代理：hard filter，`>=60` 强分全收，`[20,60)`
按每 source seed-shuffle 后概率抽样，成功 quota=2，再按 FIFO sweep；fast lane、真实延迟、
domain health 和持久 FTRL 权重因公共语料缺失而明确不模拟。

| topic | harvest AUC random / FIFO / current admission / score-priority | Recall@200 random / FIFO / current / priority |
|---|---:|---:|
| course | 0.200 / 0.331 / 0.026 / 0.264 | 0.357 / 0.490 / 0.026 / 0.533 |
| faculty | 0.103 / 0.144 / 0.042 / 0.389 | 0.276 / 0.330 / 0.045 / 0.622 |
| student | 0.134 / 0.127 / 0.000 / 0.197 | 0.309 / 0.474 / 0.000 / 0.441 |

以上 current admission 数字是在 production 与 benchmark 共享 centered fusion、空模型
预测 0.5（ML 调整为 0）的 parity 修复后生成的；完整产物为
`.artifacts/g2-benchmark/webkb-neutral-fusion-report.json`。`score_priority` 仅是反事实，
不代表当前 scheduler。最重要的结论是 current admission
在三类 topic 上都远低于不做 relevance admission 的 FIFO，并很快耗尽 frontier；
student 完全没有找到 reachable positive。当前的 20/60 门槛、线性概率和每页 quota=2
共同造成严重早期剪枝。

## 改进优先级

1. **P0：重做 admission exploration budget。** 保留 sweep 持久契约，但至少为低分链接
   预留有界探索配额；在 shadow replay 中同时报告 admission recall、frontier exhaustion、
   Recall@budget 和 cost/positive，不能只看已命中样本的成本。
2. **P0：修复 student page/link scorer。** 增加 token-aware 词法、anchor/neighborhood
   组合特征和跨站校准；当前 link threshold-60 为零召回。
3. **P1：正文 block selection。** 短页 F1 仅 `0.093`，应引入 block density、链接密度、
   重复模板统计和长度分层阈值。
4. **P1：补 WHATWG path/relative resolution。** URL false-accept 已清零，但 parser exact
   `0.663`、canonical exact `0.707`，主要剩 pathname mismatch。
5. **P1：词条审批质量。** 保持语言无关的统计口径，增加 generic-term/stopword 诊断、
   更严格的 held-out lift 下限和人工 review gold，尤其针对 student。
6. **P1：输入编码监控。** 当前 11 页（`0.80%`）进入 byte-preserving
   `surrogateescape` 诊断路径，已经没有 replacement retry；仍应把该计数接入 capture
   质量看板，防止上游解码退化。
7. **P2：建设项目自有 time-split crawl replay。** 记录 selection probability、策略版本、
   candidate-set 摘要、真实请求/渲染/字节成本、topic/duplicate/hub reward，才能验证
   fast lane、pending、在线 FTRL 和反事实策略，而不是从公共静态语料外推。

## 复现

```bash
rtk python3 scripts/benchmark_g2_url_wpt.py \
  --proxy http://127.0.0.1:20171 \
  --output .artifacts/g2-benchmark/url-wpt-after-numeric-host-fix.json

rtk python3 scripts/benchmark_g2_readable_text.py \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --all \
  --output .artifacts/g2-benchmark/readable-text-full-after-fix.json

rtk python3 scripts/benchmark_g2_webkb.py \
  --webkb-root .artifacts/g2-benchmark/webkb/ilp-data \
  --output .artifacts/g2-benchmark/webkb-report.json \
  --baseline-output .artifacts/g2-benchmark/webkb-baseline.json
```

更详细的数据来源、泄漏控制和指标定义见
`docs/g2-readable-text-benchmark.md` 与 `docs/g2-webkb-benchmark.md`。
