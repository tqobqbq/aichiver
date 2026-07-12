# 未决事项与已接受未实现目标

本文只收录**当前真实未决**的问题和**已明确接受但尚未实现**的目标。已决策事项不再在此保留清单——决策记录见 `docs/review-decisions.md` 与各主文档；历史上本文件中全部划线条目均已落地或被取代（其中"`validated`/`rolled_back` 状态已落地"一条记录有误：实际落地的包状态词汇是 staging/candidate/approved/frozen/refused/autonomous/finalized，见 `route_packages/lifecycle.py`）。

最后整理：2026-07-10（文档一致性清理轮）。

## A. codec 引擎已接受的三项移植（2026-07-04 评估接受，未实现）

来源：已删除的《Analytical Assessment of webarchiver Against the Requested Codec and Assertion Requirements》。同轮评估**已否决**运行时 LLM 仲裁（运行时保持全确定、fail-closed；LLM 只做离线修复）。

1. **attr-bag 规范化**：`template_tree/canon.py` 目前只折叠空白；HTML 属性顺序或引号风格变化（内容未变）会被判为 drift 产生误报。目标是在断言前对属性做排序/风格归一，消除这类假漂移。（注意与 2026-07-05 canonical-form 决策协调：强规则规范形、不引入属性名等价类、不做子树 hash。）
2. **路径级 drift 定位**：`DriftItem` 目前只携带洞路径/种类/原因，无 JSON-Pointer 式精确 DOM 路径（`template_tree/extract.py`）。补上后离线修复 LLM 可直接定位出错节点。
3. **mutation 语料回归集**：一套人为变异页面样本（改属性、换顺序、插节点等）驱动的回归测试，验证 codec 断言"该报的报、不该报的不误报"。当前无对应测试。

## B. 调度与礼貌层（明确远期目标）

- **runtime pacing / 域级礼貌层 / 公平性**：g2 重构删除了 robots/sitemaps/rate_limits（零调用方的虚构礼貌层），决策为"待真实需求出现再建"。保留为远期目标；实现时以进程内状态派生，不建持久控制表（`docs/requirements-and-framework.md` Frontier 节）。
- **recrawl 信号级联**：利用 WebSub / IndexNow / sitemap lastmod 等站方信号驱动重抓，作为主线二 frontier 的候选来源；当前重访完全由 sweep 的轮次语义承担（每轮对每条 `get_urls` 至少尝试一次，`last_attempted_at` 早于本轮起点即到期），没有信号驱动的定向重抓（`docs/g3-external-ai-crawler-research.md` E.2、`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md` §4）。

## C. 候选发现学习信号（源自已删除的 candidate-discovery-learning.md 中仍有效的目标）

原文的分层队列、probe/Thompson 探索、9 项加权公式、robots 门已被 g2 方案明确取代；以下目标仍未被任何现行机制覆盖，保留为远期方向：

- **桥接页价值**：文本不相关但通向高价值页面的链接（tunneling/bridge）当前没有专门信号；与本文附录 A.2（双头架构论证，见《链接选择与优先级研究报告》）同源。
- **内容级去重阶梯**：当前只有精确/结构化 `content_signature`（`frontier_content_signature.py`）与 readable-text 的 simhash 风格签名；无跨页近似去重驱动的链接扩展抑制。
- **domain/template 历史统计特征**：host/path 模式的历史产出率、模板簇收益等聚合特征未进入 FTRL 特征向量（当前只有 hashed URL/anchor 特征）。
- **trap / 无限空间规避**：现有 trap penalty 之外，无日历/无限参数组合的系统性检测。

## D. 主线三生成与治理（明确远期目标）

- **异构双模型交叉审查**：Codex 生成 → Claude 审查（反之亦然）；当前 production_review 只有单一注入 runner（`docs/g3-final-ai-site-crawler-design.md` §7.5）。
- **自治 daemon 与容器/网络隔离**：`run_autonomous_once` 已落地；常驻 daemon 与更强隔离仍远期（同上 §13；亦见 `docs/worker-isolation-matrix.md` 的未来 OS/container sandbox 边界）。
- **Phase-3 代表性样本选择**：`run-topic` 触发生成时未挑选代表性 HTML 样本，仅用 apex 计数（`docs/g4-integrated-run-topic.md`）。
- **`analyze_html` 平台批量触发**：契约要求脚本实现该 hook，但平台侧"抓到大量同域 URL 时触发"的调用方尚未实现（`docs/script-authoring.md`）。

## E. 治理与运维（明确远期目标）

- **rollout records 与自动质量熔断**：带版本/范围/限额/失败阈值的发布记录、指标越阈自动冻结；当前只有 trial 失败冻结与 production_review 冻结（`docs/rollout.md`）。
- **包版本恢复（rollback to previous stable）**：现行 rewrite 流程是拒旧包、开新 staging 包，无恢复上一稳定版本机制（`route_packages/lifecycle.py`）。
- **manifest 升级为完整 reviewed route-rule artifact**：当前是轻量 `manifest.json` 契约（`docs/repository-structure.md` 短板节）。

## F. 采集面（明确远期目标，非一期承诺）

- **浏览器扩展单页采集 / 时间窗口采集 / 离线缓冲**：浏览器扩展已整体删除（原先只承担 human handoff，该通道随 2026-07-10 POST fire-once 重构移除；`routes_plugin.py` 现报告 `stable_capabilities=[]`、`browser_ingest_supported=False`）；方案见 `docs/plugin.md`。
- **加密会话导入 + 域名白名单 + 吊销/过期**：`docs/security.md` 会话复用模型的未实现部分，依赖上一条的扩展采集通道。
