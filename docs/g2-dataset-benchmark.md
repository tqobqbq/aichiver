# G2 公共数据集验证

本文只记录仍有现行实现的离线基准。公共语料不能替代 crawler、数据库、网络和在线模型的项目级测试。

## 覆盖范围

| 数据集 | 直接验证 | 不能验证 |
|---|---|---|
| WHATWG WPT `urltestdata.json` | benchmark 内部 URL canonicalization heuristic 与部分 WPT URL 序列化样例的差异 | 持久 `canonical_wire_url` 身份、URL 去重/准入、安全策略、robots、数据库冲突和真实网络行为 |
| Dragnet corrected corpus | readable text、正文保留、boilerplate 泄漏和确定性 reward probes | topic gold、负例质量、真实 frontier utility |

## 复现

以下命令从仓库根目录执行；使用模块入口以确保 `benchmarks` 可导入。
第三方语料和报告写入 gitignored 的 `.artifacts/`。发布结果时记录代码版本、上游 revision、完整参数与实际输入，
不为 dataset、HTML、gold 或报告建立摘要身份。

WPT 报告在 `input.text` 中保存一份原始 JSON 文本（包含原有 BOM），以 `selected_case_indices` 记录实际选取顺序；
直接传入 case iterable 时使用 `input.cases` 保存结构化输入。Dragnet 报告按 page ID 保存一份 HTML/Corrected 原文，
另记录 split/page ID 选择顺序，跨 split 不重复正文；`--seed` 是默认 `0` 的显式整数。

```bash
rtk proxy python3 -m scripts.benchmark_g2_url_wpt \
  --dataset .artifacts/g2-benchmark/urltestdata.json \
  --output .artifacts/g2-benchmark/url-wpt.json

rtk proxy python3 -m scripts.benchmark_g2_readable_text \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --all \
  --output .artifacts/g2-benchmark/readable-text-report.json
```

## 结论口径

WPT 报告只比较 benchmark 内部 heuristic 与 WPT 预期序列化。该 heuristic 会删除部分 tracking query、排序参数并收缩部分尾斜杠，不进入 production package，不定义数据库中的 `canonical_wire_url` 身份，也不是 URL 去重或 admission 路径；parser mismatch 不能解释成持久身份或安全策略缺陷。Dragnet 结果只证明 readable-text 的确定性行为，不证明主题相关性或在线 reward。
