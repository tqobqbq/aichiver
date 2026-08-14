# G2 公共数据集验证

本文是 G2 离线基准入口，只汇总公共数据能直接验证的能力、可复现命令、最近可核对的结论和缺口。它不把公共静态语料外推为完整 crawler 验收，也不保存逐轮修复日志。

## 覆盖范围

| 数据集 | 直接验证 | 不能验证 |
|---|---|---|
| WHATWG WPT `urltestdata.json` | URL parser/serializer、canonical identity 与产品安全拒绝的分离口径 | robots、domain health、数据库冲突、真实网络行为 |
| Dragnet corrected corpus | readable text、正文保留、boilerplate 泄漏、编码诊断和确定性 reward algebra probes | topic gold、负例质量、真实 frontier utility |
| CMU WebKB ILP | 跨校页面/链接排序、术语 proxy、固定预算 frontier replay | 完整网页出链、真实成本/延迟、fast lane、pending、持久 FTRL |

asset 分流、capture 结算与 replay 完整性、canonical upsert、sweep crash/watermark、并发礼貌、在线 FTRL 持久化和人工 review workflow 仍应由单元/集成测试及项目自有 replay 验证，不能标成公共数据集已覆盖。

## 复现

先按 `docs/setup-local.md` 安装项目。第三方语料和报告均写入 gitignored 的 `.artifacts/`；发布结果时必须记录代码版本、上游 revision 或 dataset fingerprint 和完整参数。

```bash
# WPT：优先传入固定的本地 snapshot；省略 --dataset 才会下载当前上游文件。
python3 scripts/benchmark_g2_url_wpt.py \
  --dataset .artifacts/g2-benchmark/urltestdata.json \
  --output .artifacts/g2-benchmark/url-wpt.json

# Dragnet：完整官方 train + test manifest。
python3 scripts/benchmark_g2_readable_text.py \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --split both --all \
  --output .artifacts/g2-benchmark/readable-text-report.json

# WebKB：四校 leave-one-university-out。
python3 scripts/benchmark_g2_webkb.py \
  --webkb-root .artifacts/g2-benchmark/webkb/ilp-data \
  --output .artifacts/g2-benchmark/webkb-report.json \
  --baseline-output .artifacts/g2-benchmark/webkb-baseline.json
```

数据获取、gold、泄漏控制和完整指标分别见 `docs/g2-readable-text-benchmark.md` 与 `docs/g2-webkb-benchmark.md`。WPT 脚本可用 `--download-url`/`--proxy`，但代理地址属于单次运行环境，不应写入持续文档。

## 已记录结果

下表区分“仍有可复核口径”与“必须重跑”。引用的历史 JSON 没有提交到 Git，当前工作区也不存在，因此数值只能视为已记录 checkpoint，不能证明当前 dirty working tree 的表现。

| 基准 | checkpoint | 结论 |
|---|---|---|
| WPT HTTP(S) scope | 514 cases；TP/FN/FP/TN=`159/88/0/267`；acceptance accuracy `0.829`；parser exact `0.663`；canonical exact `0.707` | 当次产品策略没有接受 WPT 明确失败项；主要兼容缺口转为 pathname/relative serialization。部分 FN 是 credentials/local/reserved 的有意安全拒绝，recall 不能单独作为产品目标。 |
| Dragnet train+test | 1,381/1,381；token P/R/F1=`0.489/0.749/0.592`；raw HTML fallback `0`；48/48 probes passed | fail-closed 提取已验证；短页 boilerplate precision 与长页边界 recall 仍弱。详见 readable-text 文档。 |
| WebKB | 无当前有效数字 | 旧数值对应已被替换的 scorer 输入契约；必须按 `g2-webkb-visible-dom-frontier-v2` 重跑后才能形成 baseline。 |

## 仍有效结论与限制

- WPT 同时包含 WHATWG 行为与本项目更严格的安全策略。报告必须把 parser mismatch 与 policy rejection 分开，不能以提高 recall 为由放宽 credentials/local/reserved 拒绝。
- Dragnet 证明 readable-text 的确定性行为，不证明主题相关性或在线 reward。下一步证据目标是按长度分层的 block selection，而不是继续叠加全局 class-name 黑名单。
- WebKB 必须同时报告 admission recall、frontier exhaustion、Recall@budget 和 cost/positive；只看已命中样本成本会隐藏早期剪枝。
- 公共数据没有 selection probability、策略版本、真实请求/render/字节成本、topic reward 或在线模型状态。验证 fast lane、pending、FTRL 和反事实策略需要项目自有 time-split crawl replay。
