# 审计收尾：孤儿代码删除与决策登记执行计划

状态：已完成（2026-08-30）。

记录日期：2026-08-28。依据是 2026-08-28 全库精简审计的核查结论（证据见第 1 节，
均为当日对 dirty working tree 的实测，不引用历史数字）。

## 0. 交付边界

- **Owner 决定（2026-08-28）：`src/aichiver/site_ai/template_tree/` 继续保留。**
  本计划不删除、不迁移、不改写 template_tree 本体（含 `tool.py` 与全部配套测试），只做决策登记。
- 本计划不触及 schema，不需要 schema WP 的 8 处同步收口。
- 与在飞计划的边界（本计划执行阶段）：`capture/escalation/` 与 proxy 运行面的退役由
  [2026-08-27-maximal-schema-and-code-deletion-execution-plan.md](2026-08-27-maximal-schema-and-code-deletion-execution-plan.md)
  的 WP1 拥有（当时工作树处于半执行状态：源文件已清空为 0 字节、测试为占位 stub）。本计划**不重复、不接管**该项；
  两计划无依赖，可并行执行。后续物理删除见第 9 节执行记录。
- 每个 WP 一个独立 commit，可单独 revert；每个 WP 结束时 `make test` 必须全绿。

## 1. 审计结论与证据（2026-08-28 实测）

### 1.1 保留决定：template_tree

- 规模：生产代码 11,187 行（占 `src/aichiver` 生产树 99,097 行的约 11.3%），
  配套单元测试 7,437 行（`tests/unit/site_ai/template_tree/`）。
- 现状：生产代码零调用方。唯一生产引用是
  `src/aichiver/site_ai/authoring/generation/capabilities.py:36` 列出的文档文件名
  `template-tree-codec-contract-reference.md`；`tool.py` 的 6 个 LLM 可调用入口
  （`induce_page_codec` 等）除测试外无调用者。
- Owner 于 2026-08-28 明确决定保留，定性为 authoring 能力储备 / 可选 codec 参考。
  按 README 文档权威规则，该决定须登记（WP-A），避免后续审计重复标记为死代码。

### 1.2 确认删除对象（零引用证据）

以下三个模块在 `src/` 与 `tests/` 全树中除自身定义外**零引用**（含模块名、导出符号名、
字符串/动态引用三种口径的 grep 复核）：

| 文件 | 行数 | 内容 | 证据 |
|---|---|---|---|
| `src/aichiver/replay/render_interpretation.py` | 82 | render 解释辅助 | 无任何 import/测试/字符串引用 |
| `src/aichiver/runtime_safety.py` | 23 | SQLAlchemy cext 禁用辅助（`disable_sqlalchemy_cext_runtime` / `sqlalchemy_cext_disabled_env`） | 同上 |
| `src/aichiver/site_ai/authoring/process/environment.py` | 18 | `site_ai_cli_env()` | 同上（符号名单独 grep 亦为空） |

**误删防护清单**——以下模块静态扫描同样呈"零 import"，但经核实是以字符串路径拉起的
活代码，**不得删除**：

- `src/aichiver/main.py`：pyproject console script `aichiver = "aichiver.main:main"`，
  Makefile `python3 -m aichiver.main`；
- `src/aichiver/composition/execution_worker_entrypoint.py`、
  `governance_worker_entrypoint.py`：以模块路径字符串 spawn
  （`execution.py:41`、`worker.py:75`、`governance.py:45`）；
- `src/aichiver/site_ai/authoring/process/lock_guard.py`：以脚本文件路径执行
  （`tree.py:394` 的 `Path(__file__).with_name("lock_guard.py")`）。

### 1.3 旧待办对账：code-simplification-execution-plan.md phase 4 遗留项

四条遗留待办中三条已在 2026-08-24～27 重构中实际完成，文档未更新：

| 遗留待办 | 实测结论 |
|---|---|
| template plan cache 生命周期与容量上限 | **已完成**：`template_tree/plan.py` 为有界 LRU（默认 256，`AICHIVER_CODEC_PLAN_CACHE_SIZE` 可调），并有 `plan_cache_info` / `clear_plan_cache` |
| 模板归纳复杂度上界（避免无界 O(n·m)/O(k²) fallback） | **已基本完成**：`induce/` 内有显式上界（`_ENVELOPE_EVIDENCE_LIMIT`、`_HYBRID_KEYED_ROW_CANDIDATE_LIMIT`、`_HYBRID_LOCAL_ANCHOR_LIMIT` 等） |
| 前端 Overview 单一聚合 DTO + 定向轮询失效 | **已完成**：`frontend/src/features/overview/` 只调用单一 `/api/overview` 聚合端点 |
| readability / DOM 证据共享解析树 | **部分完成**：`readable_text_and_signal` 已单遍产出文本与 readability 信号；`features.py:300` 的 `_dom_evidence(bounded_document, signal)` 仍对同一 bounded document 独立解析一遍。该路径仅在 learning policy 启用时进入生产热路径（当前 disabled），登记为可选优化，本计划不实施 |

### 1.4 已排除的假线索（登记以避免重复审计）

- `learning/topic/term_mining.py`（831 行，纯算法层）与
  `application/learning/term_mining.py`（784 行，语料构建 + 审核生命周期）是分层不是重复；
- `src/site_package_sdk/` facade 仅 9 行，复用实现包 canonical `__all__`，符合决策登记；
- `site_ai/extensions/frontier.py`（领域策略）与
  `application/execution/frontier/runner.py`（编排）是分层不是重复。

## 2. Work package 总览与依赖

| WP | 内容 | 依赖 | 触及代码 | 触及 schema |
|---|---|---|---|---|
| A | template_tree 保留决定登记（只改 docs） | — | 否 | 否 |
| B | 删除 3 个孤儿模块 | — | 是（纯删除） | 否 |
| C | 旧待办对账收口（只改 docs） | — | 否 | 否 |

三个 WP 相互独立，可任意顺序或并行；与 08-27 极限删减计划亦无依赖。
建议顺序 A → B → C（先登记决定再动代码，符合"owner 决定优先"的维护规则）。

## 3. WP-A — template_tree 保留决定登记

1. `docs/review-decisions.md` 增加一条现行决定（建议放入 Site-AI / Authoring 相关小节）：
   - template_tree 于 2026-08-28 经 owner 决定保留，定性为 authoring 能力储备与可选
     codec 格式参考（对应 `docs/template-tree-codec-contract-reference.md`）；
   - 当前生产零调用方是已知且接受的状态，不作为死代码或待删项处理；
   - 后续接线（如 authoring 生成面调用 `tool.py`）需另行决策，不由本条隐含。
2. `docs/current-state-and-architecture-debt.md` 在"已建立的 ownership"或合适小节补一句：
   template_tree 无生产消费者属保留的能力储备，不列为证据缺口或未完成项。
3. 不改任何代码。

验收：两处文档措辞与本文 1.1 一致；`make test` 不受影响（纯文档）。

## 4. WP-B — 删除 3 个孤儿模块

步骤（每删一个先做双确认再 `git rm`）：

```bash
# 双确认口径：模块名 + 导出符号名，src 与 tests 全树
grep -rn "render_interpretation" src/ tests/ --include='*.py'
grep -rn "runtime_safety\|disable_sqlalchemy_cext_runtime\|sqlalchemy_cext_disabled_env" src/ tests/ --include='*.py'
grep -rn "authoring.process.environment\|site_ai_cli_env" src/ tests/ --include='*.py'

git rm src/aichiver/replay/render_interpretation.py
git rm src/aichiver/runtime_safety.py
git rm src/aichiver/site_ai/authoring/process/environment.py
```

注意事项：

- 严禁顺手扩大范围触碰 1.2 节"误删防护清单"里的字符串拉起模块；
- `capture/escalation/` 在本计划执行时属 08-27 计划 WP1，本 WP 不碰（即使当时看到 0 字节文件也不处理）；后续已按第 9 节授权清理；
- 三个文件均无对应测试文件，无需删测试。

验收：

```bash
python3 -m pytest --collect-only -q 2>&1 | tail -3   # strict collect 无 import 错误
make test                                             # 全量单测 + contract 全绿
```

## 5. WP-C — 旧待办对账收口

1. 按 1.3 节结论更新 `docs/code-simplification-execution-plan.md` 的遗留待办清单：
   三条已完成项标注完成状态与落地位置；该文档若已按维护规则整体转为历史记录，
   则只需在其顶部注明"遗留项对账见本文"并链接本文。
2. "DOM 证据第二遍解析"作为可选优化登记到
   `docs/current-state-and-architecture-debt.md`（明确：仅 learning 启用后才进入热路径，
   不是当前生产问题）。
3. 1.4 节的假线索排除结论并入本文即视为登记完成，不改其他文档。

验收：文档间不出现互相矛盾的待办状态；不改代码。

## 6. 全局验收门

全部 WP 完成后：

```bash
make test                                   # 全绿
python3 -m pytest --collect-only -q        # strict collect 无错误
grep -rn "render_interpretation\|runtime_safety\|site_ai_cli_env" src/ tests/   # 为空
make local-gate                             # 环境可用时执行
```

commit 拆分：WP-A、WP-B、WP-C 各一个 commit，B 的 commit message 注明
"零引用孤儿删除，证据见 2026-08-28 计划 1.2 节"。

## 7. 明确不做（本计划范围外）

- template_tree 本体的任何改动（owner 决定保留，整体冻结，含 `tool.py`）；
- `capture/escalation/` 与 proxy 运行面（本计划原始边界，归 08-27 极限删减计划 WP1）；后续物理清理见第 9 节；
- learning 机制约 8,900 行（`learning/` 5,574 + `application/learning/` 3,330）：
  主线二本体，08-24 计划 §3.3 列为必须保留的复杂度；
- frontier / 结算一致性复杂度（冻结四字段 baseline、CAS 矩阵、COMMIT-unknown 回读）：
  "数据正确性 > 吞吐"约束的直接产物，且 WP-04 已决定不按行数机械拆分；
- DOM 证据第二遍解析的实际优化（只登记，不实施）；
- 真实模型 B5 冒烟（属 08-24 重构自身的收尾项，不混入本计划）。

## 8. 规模与风险

- 原计划 WP-B 的净删除为 3 个生产文件、约 123 行；后续授权清理另行物理移除了 WP1 的退役占位源文件/测试、
  两个空模块和 `ProxyHealth` 定义；全程不触 schema、API 或 package contract。
- 风险：极低。三个删除对象经模块名 + 符号名双口径核实为全树零引用；
  回滚方式为逐 commit `git revert`。
- 主要价值不在行数，而在：① owner 决定进入决策登记，终止 template_tree 的重复审计；
  ② 三条已完成待办从文档中销账，避免后续把已完成项再排期。

## 9. 执行结果（2026-08-30）

- WP-A、WP-B、WP-C 已完成；审计记录中的 `runtime_safety.py` 路径已按当前树校正为
  `src/aichiver/runtime_safety.py`。
- 额外空文件审计删除了无引用、未跟踪且不属其他 WP 的 `src/aichiver/db/url_digest.py`；未发现源码中的 NUL 字节。
- 2026-08-30 经 owner 明确授权，继续完成 08-27 WP1 遗留的物理删除：移除 `capture/escalation/` 全部源文件与占位
  测试、`db/models/proxies.py`、`runtime/context/proxies.py`，并删除唯一无引用的 `ProxyHealth`；布局契约与现行文档已同步。
  显式 per-request `proxy_url` transport 及其覆盖测试保留。
- 严格收集成功；`make test` 为 `3314 passed, 468 deselected`；删除对象的模块名与导出符号复核均无输出。
- 默认本地 artifact root 的 gate 仅因既有 13-byte 物理孤儿 pack 不 ready；不修改该本机产物时，使用临时干净
  artifact root 的同一 productization gate 全部 ready。
- 当前工作树在执行前已包含大量跨计划未提交改动，未自动创建 WP commit，以免把无关改动并入本计划提交。
