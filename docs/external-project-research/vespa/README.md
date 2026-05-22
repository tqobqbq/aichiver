# Vespa

## 基本信息

- 类型：search / recommendation serving and ranking platform
- 主线归属：主线 2
- 项目页：<https://vespa.ai/>
- 文档：<https://docs.vespa.ai/>

## 为什么纳入

Vespa 把检索、特征、ranking profiles、judgments、部署和评估放进可运维的 serving system。WebArchiver 的 topic scorer 目前已经有 scorer version、evaluation report 和 activation gate；本轮补齐 `GET /api/topic-review/scorer-deployment-profile`，把面向操作者的 compact model/version deployment 视图挂到 topic review 控制面。

它提醒本项目：topic hit 判断不应长期停留在静态启发式函数。即使暂时不引入完整 learning-to-rank，也应该把 feature logging、模型版本、线上选择证据、activation decision 和 online evaluation 串成可审计闭环。

## 公开资料里的实现框架细节

- Vespa 使用 schema 和 ranking profiles 描述字段、特征和排序表达式。
- rank feature / summary feature 可以支持 feature logging，让离线 judgment、debug 和训练复现有输入。
- application package 与 deployment flow 把配置、ranking 模型和服务部署绑定为可版本化工件。
- judgments、query sets 和 evaluation 让排序质量可以离线比较；线上系统则需要对模型版本和指标持续观测。

## 与 WebArchiver 的相同点

- 都需要把 ranking/scoring behavior 版本化。
- 都需要保存 feature evidence，便于解释一次 frontier decision 为什么选择某个 URL。
- 都需要在候选策略激活前比较 baseline 和 candidate。

## 与 WebArchiver 的关键差异

- Vespa 是通用 search/recommendation serving platform；WebArchiver 的 ranking 主要服务 crawler frontier 和 topic hit 判断。
- Vespa 处理实时 serving 和大规模索引；WebArchiver 现阶段更需要小规模、可审查、可回放的 model ops 原语。
- WebArchiver 的 scorer 还混合 topic relevance、crawl yield 和 archive utility，需要比通用搜索排序多保存 crawl outcome evidence。

## 对本项目的启发

- scorer version API 应提供 `model_ops_summary`，直接暴露 status、base version、example count、activation decision、false positive regression、parameter drift 和 validation holdout。
- scorer deployment profile 应结合 MLflow Model Registry 的 model version / aliases / tags 思路，返回 active scorer、candidate/rejected counts 和 deployment readiness，而不是要求 operator 扫描完整 training report。
- topic link observation 应继续向 feature logging 靠拢，把 DOM context、anchor/text match、branch yield 和人工 label 作为可复用训练特征。
- activation gate 应逐步从单次 report 扩展到 online evaluation：按 scorer version 观察 capture success、topic label precision、saved information hit rate 和 drift。
- ranking profiles 的概念可映射为 WebArchiver 的 scorer descriptor / frontier strategy descriptor，避免 hard-coded scorer 难以审查。

## 建议优先借鉴

1. ranking profiles / scorer descriptors。
2. feature logging for offline evaluation。
3. model/version deployment summary，包含 `validation_holdout` 和 `mlflow-vespa-inspired-topic-scorer-deployment-profile-v1` 这类 compact evaluation / deployment evidence。
4. judgments and online evaluation for activation gates。

## 参考资料

- <https://vespa.ai/>
- <https://docs.vespa.ai/en/ranking.html>
- <https://docs.vespa.ai/en/application-packages.html>
