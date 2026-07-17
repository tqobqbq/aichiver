# 未决事项与已接受未实现目标

本文只收录**当前真实未决**的问题和**已明确接受但尚未实现**的目标。已决策事项不再在此保留清单——决策记录见 `docs/review-decisions.md` 与各主文档；历史上本文件中全部划线条目均已落地或被取代（其中"`validated`/`rolled_back` 状态已落地"一条记录有误：实际落地的包状态词汇是 staging/candidate/approved/frozen/refused/autonomous/finalized，见 `route_packages/lifecycle.py`）。

最后整理：2026-07-14（codec 数据集基准与修复轮）。

## A. codec 引擎已接受但仍未实现的一项移植

来源：已删除的《Analytical Assessment of webarchiver Against the Requested Codec and Assertion Requirements》。同轮评估**已否决**运行时 LLM 仲裁（运行时保持全确定、fail-closed；LLM 只做离线修复）。

1. **路径级 drift 定位**：`DriftItem` 目前只携带洞路径/种类/原因，无 JSON-Pointer 式精确 DOM 路径（`template_tree/extract.py`）。补上后离线修复 LLM 可直接定位出错节点。

2026-07-14 已完成另外两项：attr-bag 等价匹配保留 exact/KMP 快路径，并对完整标签的属性顺序、单双/合法无引号做语义 fallback；mutation 回归已纳入 SWDE/Dragnet codec 基准，覆盖等价语法、真实属性变化、数据变化、必填删除、稳定结构和 foreign route。详见 `docs/codec-dataset-benchmark.md`。

## B. 调度与礼貌层（明确远期目标）

- **runtime pacing / 域级礼貌层 / 公平性**：平台被动 capture 使用按 apex id 键控的进程内 fixed-window LRU；
  淘汰、重启和每个新主动 plan 子进程都会重置，不提供跨进程/Pod 全局额度。仍待容量验证的是 LRU 大小、
  多窗口默认值和高基数淘汰频率；若未来重新要求跨进程强配额，需要单独引入共享 broker/storage，而不是
  把当前内存结构描述成全局保证。
- **recrawl 信号级联**：利用 WebSub / IndexNow / sitemap lastmod 等站方信号驱动重抓，作为主线二 frontier 的候选来源；当前重访完全由 sweep 的轮次语义承担（每轮对每条 `get_urls` 至少尝试一次，`last_attempted_at` 早于本轮起点即到期），没有信号驱动的定向重抓（`docs/g3-external-ai-crawler-research.md` E.2、`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md` §4）。

## C. 候选发现学习信号（源自已删除的 candidate-discovery-learning.md 中仍有效的目标）

原文的分层队列、probe/Thompson 探索、9 项加权公式、robots 门已被 g2 方案明确取代；以下目标仍未被任何现行机制覆盖，保留为远期方向：

- **桥接页价值**：文本不相关但通向高价值页面的链接（tunneling/bridge）当前没有专门信号；与本文附录 A.2（双头架构论证，见《链接选择与优先级研究报告》）同源。
- **内容级去重阶梯**：当前只有精确/结构化 `content_signature`（`frontier_content_signature.py`）与 readable-text 的 simhash 风格签名；无跨页近似去重驱动的链接扩展抑制。
- **domain/template 历史统计特征**：host/path 模式的历史产出率、模板簇收益等聚合特征未进入 FTRL 特征向量（当前只有 hashed URL/anchor 特征）。
- **trap / 无限空间规避**：现有 trap penalty 之外，无日历/无限参数组合的系统性检测。

## D. 主线三生成与治理（明确远期目标）

- **异构双模型交叉审查**：Codex 生成 → Claude 审查（反之亦然）；当前 production_review 只有单一注入 runner（`docs/g3-final-ai-site-crawler-design.md` §7.5）。
- **主动计划 scheduler 的多进程运行**：单进程 `ActivePlanScheduler` 已按 id 轮转、填充有界 ready pool，并在完整空轮后等待最近 `next_run_at`；每次 slice 由 `PlanProcessExecutor` 在可终止子进程中执行，同 script ID 发布/冻结可通过共享 filesystem gate drain 这些 plan supervisor。仍未解决多 scheduler/多 Pod 的 plan claim/lease、leader election 和百万计划容量压测；该 gate 不覆盖被动 capture/render/API frame，也依赖共享 package filesystem。
- **Phase-3 代表性样本选择**：`run-topic` 触发生成时未挑选代表性 HTML 样本，仅用 apex 计数（`docs/g4-integrated-run-topic.md`）。
- **`analyze_html` 平台批量触发**：契约要求脚本实现该 hook，但平台侧"抓到大量同域 URL 时触发"的调用方尚未实现（`docs/script-authoring.md`）。

## E. 治理与运维（明确远期目标）

- **rollout records 与自动质量熔断**：带版本/范围/限额/失败阈值的发布记录、指标越阈自动冻结；当前只有 trial 失败冻结与 production_review 冻结（`docs/rollout.md`）。
- **包版本恢复（rollback to previous stable）**：现行 rewrite 流程是拒旧包、开新 staging 包，无恢复上一稳定版本机制（`route_packages/lifecycle.py`）。
- **manifest 升级为完整 reviewed route-rule artifact**：当前是轻量 `manifest.json` 契约（`docs/repository-structure.md` 短板节）。

## F. 采集面（明确远期目标，非一期承诺）

- **浏览器扩展单页采集 / 时间窗口采集 / 离线缓冲**：浏览器扩展已整体删除（原先只承担 human handoff，该通道随 2026-07-10 POST fire-once 重构移除；`routes_plugin.py` 现报告 `stable_capabilities=[]`、`browser_ingest_supported=False`）；方案见 `docs/plugin.md`。
- **加密会话导入 + 域名白名单 + 吊销/过期**：`docs/security.md` 会话复用模型的未实现部分，依赖上一条的扩展采集通道。
