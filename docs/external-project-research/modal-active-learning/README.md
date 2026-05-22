# modAL Active Learning

## 基本信息

- 类型：Python active learning framework
- 主线归属：主线 2 / 主线 3
- 文档：<https://modal-python.readthedocs.io/>
- GitHub：<https://github.com/modAL-python/modAL>

## 为什么纳入

WebArchiver 的第二条主线要求爬取过程中不断改进“链接是否命中主题”的判断。这个闭环不能只靠离线大批量训练；在十亿级 URL frontier 中，真正昂贵的是人工标注和复核资源。Active learning 的核心价值是从大量未标注候选中挑出最值得人工看的样本，例如不确定性高、靠近决策边界、或带来新颖信息的样本。

modAL 代表了一个清晰的 active learning 抽象：query strategy 从未标注池中选样本，人工/外部 oracle 给 label，learner 再更新模型。WebArchiver 当前不需要引入该库，但应借鉴它的边界：sample selection 是独立于标注 UI 和训练 job 的可审查阶段。

## 公开资料里的实现框架细节

- ActiveLearner 包含 estimator、query strategy 和 teach/update 流程。
- 常见 query strategy 包括 uncertainty sampling、margin sampling、entropy sampling。
- 多样性/新颖性采样可以和不确定性采样组合，避免只复核同一类边界样本。
- 采样阶段输出候选，label 由人工或外部系统返回；采样不等同于自动训练或自动发布模型。

## 与 WebArchiver 的相同点

- 都有大量未标注候选和有限人工复核预算。
- 都需要把不确定、高价值、新颖的样本优先送入 review。
- 都需要把 label 反馈回 scorer / frontier 策略，而不是只记录人工备注。

## 与 WebArchiver 的关键差异

- modAL 面向 Python 机器学习 estimator；WebArchiver 当前 scorer 是规则加权 + 人工 review + branch yield 指标。
- modAL 默认样本可以是内存数组；WebArchiver 必须面向十亿级 URL，用 bounded pool 和 compact evidence，不能把 raw URL / raw page text 暴露给候选接口。
- WebArchiver 的候选选择不能直接触发训练或 scorer activation；仍需 review gate 和 scorer promotion risk profile。

## 本轮落地

- 新增 `TopicLearningService.select_topic_active_learning_candidates()`。
- 新增 API `GET /api/topic-review/active-learning-candidates`。
- 候选选择从 bounded `TopicFrontierState + Url` pool 中挑选：
  - `uncertain_topic_score`：高 uncertainty 或靠近主题分数边界。
  - `novel_link_neighborhood`：score breakdown 中携带高 novelty score。
- 输出只包含 compact review evidence：`url_id`、`topic_frontier_state_id`、topic/uncertainty/priority/novelty score、sample reason、review priority、topic bucket、URL digest prefix。
- 不返回 raw URL，不创建 review queue row，不触发 labeling job，不启动训练。

## 对本项目的后续启发

1. 后续可把候选输出接到 `TopicReviewService` 的 review queue 或 Label Studio export，但仍保持采样与标注分离。
2. 采样策略应增加多样性约束，例如每个 apex domain / path signature / topic bucket 的上限，避免人工复核被单站点淹没。
3. 候选落库时应使用 `url_id + scorer_version + sample_reason + candidate_day` 作为 dedupe key，匹配已有 retention plan。
4. 完成标注后才进入 `create_learning_run()` 或 scorer promotion workflow，不能让 active learning 候选直接改变 frontier 排序。

## 参考资料

- <https://modal-python.readthedocs.io/>
- <https://github.com/modAL-python/modAL>
