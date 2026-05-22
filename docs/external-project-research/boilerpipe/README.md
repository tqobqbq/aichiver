# Boilerpipe

## 基本信息

- 类型：网页正文抽取 / boilerplate removal
- 主线归属：主线 3
- 项目主页：<https://code.google.com/archive/p/boilerpipe/>
- GitHub 镜像：<https://github.com/kohlschutter/boilerpipe>
- 论文：Boilerplate Detection using Shallow Text Features

## 为什么纳入

WebArchiver 的第三条主线要求 AI 针对站点生成爬虫脚本，并且“只保存有用信息，不重复保存网页模板框架等无用信息”。这不能只依赖 LLM 自我判断；运行时必须有可审查、可比较、不会泄露 raw DOM 的正文质量证据。

Boilerpipe 的核心启发是：网页正文和模板噪声可以先用 shallow text block features 做低成本判断，例如文本块长度、词数、块密度、相邻块模式等。WebArchiver 不需要在当前阶段完整复刻 Boilerpipe classifier，但应该把 block-level evidence 接入 readability signal 和 generated benchmark，作为生成脚本晋升/修复的质量门。

## 公开资料里的实现框架细节

- Boilerpipe 把 HTML 文档拆成 text blocks，再用浅层文本特征区分正文与 boilerplate。
- 特征重点包括文本块长度、词密度、链接密度、相邻块上下文等。
- 它适合做高吞吐正文抽取的前置过滤，不依赖浏览器渲染或 LLM。
- 目标不是理解网页语义，而是稳定剥离导航、页脚、广告、推荐链接等重复模板。

## 与 WebArchiver 的相同点

- 都需要在保留归档证据的同时，给搜索/AI/benchmark 提供低噪声正文。
- 都需要避免把导航、页脚、推荐列表误当成主题内容。
- 都需要输出紧凑质量证据，而不是保存完整 DOM 或 raw block text 到 audit payload。

## 与 WebArchiver 的关键差异

- Boilerpipe 是正文抽取库；WebArchiver 还要处理 frontier、WARC/WACZ、AI 生成脚本、结构化字段、benchmark 和治理。
- Boilerpipe 的经典实现是训练/规则混合 classifier；WebArchiver 当前只落地可审查的 block-density signal，不声明已具备完整 classifier。
- WebArchiver 还需要把该 signal 接到 generated crawler promotion/repair，而不是只返回正文。

## 本轮落地

- `readability_signal()` 新增 `text_block_density_profile`。
- profile 为 `boilerpipe-inspired-readable-text-block-density-v1`，记录：
  - `content_block_count`
  - `template_noise_block_count`
  - `candidate_content_block_count`
  - `short_block_count`
  - `max_block_text_length`
  - `average_block_text_length`
  - `average_block_word_count`
  - bounded `candidate_block_digest_prefixes`
- profile 不返回 raw block text，只返回 digest prefix 和计数。
- generated benchmark 新增质量指标 `min_candidate_content_blocks`，可以要求生成脚本保存结果至少包含 N 个候选正文块。

## 对本项目的后续启发

1. 后续可加入 link density、block position、ancestor tag、language-aware tokenization，让 `text_block_density_profile` 更接近 Boilerpipe 的真实判别能力。
2. 对同一站点多页面可聚合重复 block digest prefix，识别站点级模板块，指导 AI 生成脚本排除重复模板。
3. `generated_repair_plan` 可把 `min_candidate_content_blocks` 失败转成“扩大正文 selector / 排除列表页模板 / 降低模板噪声”的明确修复建议。
4. 长期应把 block-density signal 与 WARC/WACZ payload digest 分开：payload 归档保持完整，搜索/AI 索引只消费低噪声 useful text。

## 参考资料

- <https://code.google.com/archive/p/boilerpipe/>
- <https://github.com/kohlschutter/boilerpipe>
- <https://www.l3s.de/~kohlschuetter/boilerplate/>
