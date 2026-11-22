# G2 公共数据集验证

本文只记录仍有现行实现的离线基准。公共语料不能替代 crawler、数据库、网络和在线模型的项目级测试。

## 覆盖范围

| 数据集 | 直接验证 | 不能验证 |
|---|---|---|
| Dragnet corrected corpus | readable text、正文保留、boilerplate 泄漏和确定性 reward probes | topic gold、负例质量、真实 frontier utility |

## 复现

以下命令从仓库根目录执行；使用模块入口以确保 `benchmarks` 可导入。
第三方语料和报告写入 gitignored 的 `.artifacts/`。发布结果时记录代码版本、上游 revision、完整参数与实际输入，
不为 dataset、HTML、gold 或报告建立摘要身份。

Dragnet 报告按 page ID 保存一份 HTML/Corrected 原文，
另记录 split/page ID 选择顺序，跨 split 不重复正文；`--seed` 是默认 `0` 的显式整数。

```bash
rtk proxy python3 -m scripts.benchmark_g2_readable_text \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --all \
  --output .artifacts/g2-benchmark/readable-text-report.json
```

## 结论口径

Dragnet 结果只证明 readable-text 的确定性行为，不证明主题相关性或在线 reward。
