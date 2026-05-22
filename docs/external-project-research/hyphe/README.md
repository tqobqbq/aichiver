# Hyphe

## 基本信息

- 类型：human-in-the-loop web corpus crawler / curation tool
- 主线归属：主线 2
- 项目页：<https://github.com/medialab/hyphe>
- 文档：<https://github.com/medialab/hyphe/wiki>

## 为什么纳入

Hyphe 的核心价值不是 web-scale 抓取吞吐，而是围绕一个研究主题构建可审查的 web corpus。它把 crawler、语料边界、source review 和 crawl expansion 放在同一个工作流里，适合对照 WebArchiver 的 topic review、frontier learning 和人工复审流程。

对 WebArchiver 来说，Hyphe 提醒我们：主题命中不是一次性分类结果，而是持续的人机协作边界管理。自动发现的新链接应该带着来源、上下文、分类依据和扩展建议进入 review queue，而不是只作为未解释的 URL priority。

## 公开资料里的实现框架细节

- Hyphe 面向 human-in-the-loop web corpus building，用户会审查 crawled web entities 并决定语料边界。
- crawl expansion review 是工作流的一部分：系统发现 candidate sources，人决定哪些 source 应进入 corpus。
- crawl memory / corpus state 需要保留过去抓取和分类结果，避免重复劳动，也让后续扩展能解释来源。
- page/domain classification 与 topic boundary 需要显式呈现，防止 crawler 只沿高连通站点漂移。

## 与 WebArchiver 的相同点

- 都需要 topic-aware frontier，而不是通用 broad crawl。
- 都需要让人工 label 进入后续爬取策略。
- 都需要记录“为什么这个 source/link 被纳入或排除”的证据。

## 与 WebArchiver 的关键差异

- Hyphe 偏 web corpus curation；WebArchiver 同时要保存归档证据、可回放网页和 AI 提取结果。
- WebArchiver 已有 scorer version、branch yield 和 decision audit；Hyphe 更强调人工语料边界工作流。
- WebArchiver 的 AI-generated crawler 会产生站点特化脚本，Hyphe 不以生成脚本为主要输出。

## 对本项目的启发

- topic review 队列应优先暴露 source/corpus boundary 视角，而不只是单条 URL label。
- learning run 的 scorer version 需要给 UI 一个 model-ops 摘要：样本数、activation decision、false positive regression 和 parameter drift，而不是要求操作者解析完整 `evaluation_report`。
- frontier expansion 应保留“该 link 来自哪类 source、是否被人工纳入 topic boundary”的证据。
- 低置信扩展应该进入人工 crawl expansion review，避免自动学习把语料边界推向模板导航或高连通外围站点。

## 建议优先借鉴

1. human-in-the-loop topic boundary review。
2. web corpus source/crawl memory。
3. crawl expansion review queue。
4. 人工决策到 frontier learning 的可解释证据链。

## 参考资料

- <https://github.com/medialab/hyphe>
- <https://github.com/medialab/hyphe/wiki>
