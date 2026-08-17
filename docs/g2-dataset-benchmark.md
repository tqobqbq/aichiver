# G2 公共数据集验证

本文只记录仍有现行实现的离线基准。公共语料不能替代 crawler、数据库、网络和在线模型的项目级测试。

## 覆盖范围

| 数据集 | 直接验证 | 不能验证 |
|---|---|---|
| WHATWG WPT `urltestdata.json` | 生产 frontier canonical identity 的序列化一致性 | 安全策略、robots、domain health、数据库冲突、真实网络行为 |
| Dragnet corrected corpus | readable text、正文保留、boilerplate 泄漏和确定性 reward probes | topic gold、负例质量、真实 frontier utility |

## 复现

第三方语料和报告写入 gitignored 的 `.artifacts/`。发布结果时记录代码版本、上游 revision 或 dataset fingerprint 和完整参数。

```bash
python3 scripts/benchmark_g2_url_wpt.py \
  --dataset .artifacts/g2-benchmark/urltestdata.json \
  --output .artifacts/g2-benchmark/url-wpt.json

python3 scripts/benchmark_g2_readable_text.py \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --all \
  --output .artifacts/g2-benchmark/readable-text-report.json
```

## 结论口径

WPT 报告只比较 `canonical_frontier_key` 与 WPT 预期序列化，不把 parser mismatch 解释成安全策略缺陷。Dragnet 结果只证明 readable-text 的确定性行为，不证明主题相关性或在线 reward。
