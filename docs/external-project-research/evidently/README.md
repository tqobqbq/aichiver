# Evidently

## 基本信息

- 类型：开源 ML / data monitoring 和 evaluation 工具
- 主线归属：主线 2
- 文档：<https://docs.evidentlyai.com/metrics/preset_data_drift>
- Drift explainer：<https://docs.evidentlyai.com/metrics/explainer_drift>

## 为什么纳入

- WebArchiver 的 topic scorer 会在持续 crawl、人工 label 和 runtime outcome 中漂移；它需要 compact monitoring surface，而不是只在训练时生成一次 evaluation report。
- Evidently 的 Data Drift Preset 用 current/reference 两个数据集比较分布变化，并把 column drift、target / prediction drift 和 dataset-level drift 区分开，适合给 WebArchiver 的 labeled topic stream 定边界。

## 公开资料里的实现框架细节

- Data Drift Preset 比较 current 与 reference dataset，用自动选择的 drift 方法检测 numerical、categorical 或 text 数据分布是否显著变化。
- 官方 explainer 说明 drift 检测需要 current/reference 两份非空数据；小样本和大样本会使用不同默认方法，dataset-level drift 可以基于 drifting columns 的比例判定。
- 文档明确 prediction / target drift 也可以和 feature drift 一起评估；这对应 WebArchiver 的 topic score、人工 label 和 scorer version monitoring。

## 对本项目的启发

- `GET /api/frontier/topic-calibration-drift-profile` 采用 current/reference 的简化思想，把最近 label 切成 recent-half 和 older-half，输出 mean topic score 与 positive-label-rate delta。
- profile 只返回 counts、rates、score buckets、confusion 和 `drift_flags`，不返回 raw URL，也不复制 feature log。
- 该 endpoint 的 `evidently-river-inspired-topic-calibration-drift-profile-v1` 是 operator drift signal，不是完整 Evidently report、统计显著性测试、time-based backtest 或自动 scorer activation gate。

## 建议优先借鉴

1. 把 label / prediction monitoring 和训练评估分开。
2. 使用 current/reference 窗口比较，而不是只看全局平均。
3. 保持 monitoring payload compact，避免让 drift report 成为原始数据导出面。

## 参考资料

- <https://docs.evidentlyai.com/metrics/preset_data_drift>
- <https://docs.evidentlyai.com/metrics/explainer_drift>
