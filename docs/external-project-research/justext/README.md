# jusText

## 基本信息

- 类型：Python heuristic boilerplate removal library
- 主线归属：主线 3，兼顾主线 1 的 WET-like 派生文本和主线 2 的搜索索引质量
- GitHub：<https://github.com/miso-belica/justext>
- PyPI：<https://pypi.org/project/jusText/>
- 项目定位：基于启发式规则删除网页 boilerplate，从 HTML 中抽取非模板正文段落

## 公开资料里的实现框架细节

- jusText 使用 paragraph 级启发式分类，将段落标记为 boilerplate 或非 boilerplate。
- Python API 返回 paragraph 列表，调用方可以跳过 `paragraph.is_boilerplate` 的内容。
- 项目依赖 lxml，并提供命令行入口和语言 stoplist。
- 它适合离线正文抽取和语料构建，不负责 crawler、WARC、replay 或 AI 脚本治理。

## 与 WebArchiver 的相同点

- 都需要减少导航、广告、页脚、相关推荐等模板内容对正文和搜索索引的污染。
- 都需要把“正文派生层”与原始 HTML 证据分开。
- 都需要可解释的过滤策略，便于审查为什么某些文本被当成噪声。

## 与 WebArchiver 的关键差异

- jusText 依赖更重，并以段落分类为核心；WebArchiver 当前 fallback 需要轻量、无额外依赖、适合作为默认保守降噪。
- jusText 的 stoplist/language 选择是重要输入；WebArchiver 当前没有统一语言检测或 stoplist 管理。
- WebArchiver 需要把抽取器版本写入 search/WET metadata，并把结果用于 AI 生成脚本的保存策略反馈。

## 对本项目的启发

- 当前 fallback 可先借鉴“按明显 boilerplate 信号排除块”的思想，而不是引入完整段落分类器。
- 后续正式正文抽取工具应支持语言/stoplist 配置，并把配置写入 lineage。
- AI trial scoring 后续可以统计 useful text 与 template noise 的比例，而不是只检查脚本是否运行成功。
- 本轮已先用轻量 `readability_signal.template_noise_ratio` 落地该方向：只统计被 fallback 明确判定为可见模板噪声的 nav/header/footer 或 attribute-marked 块，并让 benchmark `quality_expectations.max_template_noise_ratio` 可以拒绝模板噪声比例过高的 successful trial。

## 建议优先借鉴

1. 增加 attribute-aware template noise 过滤，先覆盖 sidebar、related、comment、ad、share、promo 等明确负面块。
2. 后续再引入 paragraph-level confidence / boilerplate ratio。
3. 把 language/stoplist 作为正式 extractor 配置，而不是硬编码到 fallback。

## 参考资料

- <https://github.com/miso-belica/justext>
- <https://pypi.org/project/jusText/>
