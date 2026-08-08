# Codec 数据集基准

本文说明 template-tree codec 的确定性数据集基准。格式、绑定和 fail-closed 行为以 `docs/template-tree-codec-contract-reference.md` 为准；本文不是产品契约，也不记录真实 Codex 生成过程。

基准入口 `scripts/benchmark_codec_datasets.py` 禁止使用网络、subprocess 或 LLM。报告固定声明 `uses_real_llm=false` 和 `llm_policy=deterministic-candidate-simulation-only`。真实 Site-AI 评测不能替代本基准，反之亦然。

## 数据

原始网页、gold 和 JSON 报告放在 gitignored 的 `.artifacts/codec-benchmark/`，不提交到仓库。

### SWDE

- 来源：`W1ndness/SWDE-Dataset`；已记录评测 revision `e6f48bcbc9adc8adddcc596e954e2b9454bd7be8`。
- 全量为 8 vertical、80 sites、124,291 pages、32 attributes、320 ground-truth files；必须按站流式处理。
- `<NULL>` 映射为空集合，多值字段保持多值；HTML 以 `utf-8-sig` + `surrogateescape` 读取。
- 下述 checkpoint 只使用 `camera/beachaudio`、`camera/newegg`、`nbaplayer/espn`、`nbaplayer/wiki` 四站。

### Dragnet

- 来源：`seomoz/dragnet_data`；已记录评测 revision `95559bee8812387d8e2cca2e8090004319ab9602`。
- 官方 manifest 为 966 train + 415 test，共 1,381 pages。
- gold 是正文/评论文本，不是 DOM path 或结构化字段。codec benchmark 从 gold 构造正文槽和噪声槽，只验证正文保留、boilerplate leakage、volatile 标注和 round-trip；不能把它解释为模板选择 gold。

Dragnet 是 AGPL-3.0；SWDE 镜像虽声明 Apache-2.0，仍包含第三方网页抓取。仓库只保留 adapter、测试和聚合说明。

```bash
mkdir -p .artifacts/codec-benchmark

git clone https://github.com/seomoz/dragnet_data.git \
  .artifacts/codec-benchmark/dragnet_data
git -C .artifacts/codec-benchmark/dragnet_data checkout \
  95559bee8812387d8e2cca2e8090004319ab9602
tar -xzf .artifacts/codec-benchmark/dragnet_data/dragnet_HTML.tar.gz \
  -C .artifacts/codec-benchmark/dragnet_data
tar -xzf .artifacts/codec-benchmark/dragnet_data/dragnet_Corrected.tar.gz \
  -C .artifacts/codec-benchmark/dragnet_data

git clone --filter=blob:none --sparse \
  https://github.com/W1ndness/SWDE-Dataset.git \
  .artifacts/codec-benchmark/swde
git -C .artifacts/codec-benchmark/swde sparse-checkout set \
  'camera/camera-beachaudio(247)' 'camera/camera-newegg(220)' \
  'nbaplayer/nbaplayer-espn(434)' 'nbaplayer/nbaplayer-wiki(420)' \
  groundtruth/camera groundtruth/nbaplayer
git -C .artifacts/codec-benchmark/swde checkout \
  e6f48bcbc9adc8adddcc596e954e2b9454bd7be8
```

网络代理若需要，应由 Git/curl 环境配置提供，不写进本项目的持续文档或报告契约。

## 切分与策略

SWDE 页面按 `sha256(seed|vertical|site|page_id)` 稳定排序，再连续切为 induction/development/test。三段必须互斥，报告保存 page/content fingerprint；`induction_count >= 2`，development/test 均至少一页。扩大 induction count 会移动后两段起点，所以不同 `k` 的 heldout 结果不是同页因果对比。

正式选择是 `maximal`：只用 induction 样本，在覆盖全部生成页后最大化冻结 literal bytes；heldout drift 是 repair signal，不能反向弱化已观察到的稳定结构。`balanced`、`supervised` 和 `oracle_test_upper_bound` 仅作比较轨；只有 oracle 可读取 test labels，不能计为可部署结果。

Dragnet 当前使用 training manifest，经固定 seed 选择源页并生成相互分离的 induction/holdout variants。它是受控 mutation probe，不是对原始 1,381 页执行 codec induction。

## 复现

先按 `docs/setup-local.md` 安装 editable project。

```bash
# 四站 k=2 exact checkpoint 配置。
python3 scripts/benchmark_codec_datasets.py \
  --swde-root .artifacts/codec-benchmark/swde \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --site camera/beachaudio --site camera/newegg \
  --site nbaplayer/espn --site nbaplayer/wiki \
  --max-swde-pages-per-site 10 \
  --induction-count 2 --dev-count 2 --test-count 2 \
  --dragnet-cases 4 \
  --output .artifacts/codec-benchmark/report-dataset.json

# legacy clustered 与 production unified 的 paired scaling。
python3 scripts/benchmark_codec_induction.py \
  --swde-root .artifacts/codec-benchmark/swde \
  --site camera/beachaudio --site camera/newegg \
  --site nbaplayer/espn --site nbaplayer/wiki \
  --count 2 --count 5 --count 10 \
  --output .artifacts/codec-benchmark/report-induction.json

# production codec 对输入顺序的字节级不变性。
python3 scripts/benchmark_codec_order_invariance.py \
  --swde-root .artifacts/codec-benchmark/swde \
  --site camera/beachaudio --site camera/newegg \
  --site nbaplayer/espn --site nbaplayer/wiki \
  --count 2 --count 5 --count 10 \
  --output .artifacts/codec-benchmark/report-order-invariance.json
```

dataset benchmark 含 `tracemalloc`，总墙钟不能当作 inducer scaling。scaling 只在 legacy/production 各自通过独立 hard gates 后比较时间；两者算法契约不同，codec digest equality 仅作诊断。legacy 实现不可用时脚本 fail-closed。

## 指标与验收门

每次报告至少检查：

- 输入/split fingerprint、完成组数、错误阶段和支持量分母；
- induction 页 `ok`、zero drift、masked round-trip、codec text/semantic fixed point、governance；
- production 恰好一个 unified codec，forms 只表达有重复证据的互斥 DOM 形态；
- heldout status/repair signal、字段 micro-F1、record exact、mapped/overcapture 诊断；
- gold 中未映射值的比率字段只有 `gold_unmapped_value_rate`；不接受或输出旧 `extra_value_rate` alias；
- mutation 的 applicability、status、record preservation 与 round-trip 分开报告；不可适用不能记为成功或失败；
- mixed routing 的 coverage、wrong-route、candidate overlap 和 cross-label ambiguity 分开；
- Dragnet content recall、noise leakage、volatile F1、complete-without-noise 和 byte-exact round-trip；
- order benchmark 对 original/reverse/seeded-shuffle 比较完整 codec sequence bytes，而不只比较摘要。

性能结论必须附代码版本、input fingerprint、逐站结果和 hard-gate 分母。不能用总加速掩盖单站回退，也不能用放宽 maximal、fixed point、全生成页认证或 round-trip 换速度。

## 最近已记录 checkpoint

以下数据来自旧文档记录的同一四站 checkpoint；原始 JSON 没有提交到 Git，当前工作区也不存在。并且当前 dirty working tree 已修改 codec/extract/relations/residual，因此这些数值只用于保存已验证结论，不能称为当前代码基线。

### Dataset k=2

记录文件名为 `report-maximal-k2-post-v24-v12.json`，配置为四站 induction/dev/test=`2/2/2` + 4 Dragnet cases：

- 4/4 groups 完成；candidate self-consistency、text/semantic fixed point、governance 和 induction `ok` 均为 1.0。
- 8 个 SWDE heldout 为 6 drift + 2 route mismatch，natural `ok=0/8`；可映射字段 pooled micro-F1 `0.4889`（TP/FP/FN=`11/2/21`）。结构硬门通过不等于语义字段投影已解决。
- Dragnet evidence 轨正文 recall 1.0、noise leakage 0、volatile F1 1.0、round-trip 8/8；identity 仍泄漏噪声，aggressive 删除正文，说明负对照有效。

### Paired scaling

记录文件名为 `report-induction-post-v24-k2-k5-k10-v10.json`。12/12 paired runs 的双方独立 hard gates 通过：

| k | legacy total | production total | production speedup |
|---:|---:|---:|---:|
| 2 | 18.555s | 43.254s | 0.429x |
| 5 | 67.822s | 68.825s | 0.985x |
| 10 | 192.718s | 144.952s | 1.330x |
| total | 279.095s | 257.032s | 1.086x |

这个 checkpoint 只支持“随 k 增长的总体趋势优于 legacy”，不支持严格 `O(N)` 或逐站更快。总体反超主要来自 Wiki；BeachAudio、Newegg、ESPN 合计仍更慢，Newegg 是 production 最大热点。

### Order invariance

记录文件名为 `order-invariance-post-v24-k2-k5-k10.json`，记录 SHA-256 为 `6911d205a554e48a62c2c3534f9f2bc9b5a193ab9a5ec023eb29e15751c80f90`。四站 x `k=2/5/10` 的 12 rows、36 named runs 全部通过 hard gates；12/12 rows 的完整 codec sequence bytes 在 original/reverse/seeded-shuffle 间一致。该结论只适用于当时的输入 fingerprint 和代码 checkpoint，当前修改后必须重跑。

## 局限与未关闭项

- 四站、三个 k 不能代表 SWDE 80 站或真实时间漂移；尚无当前代码的 medium/full 结果。
- SWDE gold 只衡量字段值，不评价业务字段命名、站点价值或真实 author 选择；Dragnet probe 又是构造变体。
- 最近 checkpoint 的 SWDE heldout 覆盖和字段投影仍弱，不能用生成页自洽成绩掩盖。
- production 在小 k 和多个站点存在明显固定成本；优化仍必须保留 maximal、顺序不变、zero drift、fixed point、治理和 round-trip。
- 当前 codec 核心代码已有 checkpoint 后改动，发布新的准确率、速度或顺序结论前必须重跑三条命令并保存 JSON artifact。
