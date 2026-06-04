# G3 模板树归纳规格（Template-Tree Induction Spec）

最后更新：2026-06-03
状态：规格（待实现）。本文是 `docs/g3-final-ai-site-crawler-design.md` §5/§6/§16 中"页面结构推断"那一环的精确规格。

---

## 0. 一句话

> 用一棵**带标注的模板树**同时充当"差异数据地图"和"结构契约"——结构靠多页对齐**确定性**推出（无 LLM），语义有用性靠 LLM 在这棵小树上打标签。一个产物，两种读法。

读它的 `VARIANT` 节点 = 数据全集（需求 1），读它的 `FIXED` 骨架 + 统计包络 = 强断言（需求 2）。

## 1. 两条硬需求

1. **找全差异数据出现的地方**（完整性 / 召回）：不靠人列字段；数据 = 模板的补集，由多页对齐**强制浮现**。
2. **精准框架 + 强 assert**：页面 drift（上线后偏移）或"本来就错"（归纳期就不可信）都能快速、精确发现。
   - drift → 新页对不齐模板，报出**具体偏移节点地址**。
   - 本来就错 → 归纳**置信度**低则不上线（先补样本 / 转人工）。

## 2. 唯一核心产物：带标注的模板树

### 2.1 节点 schema

```text
NodeKind = FIXED | VARIANT | ITERATOR | OPTIONAL

TemplateNode {
  tag:        str               # 规范化标签名（小写）
  address:    str               # 从 root 的 CSS-ish 路径，兄弟同 tag 时带 :nth-of-type(k)
  kind:       NodeKind
  presence:   float             # 含此节点的样本占比 (0..1)
  confidence: float             # 0..1
  children:   [TemplateNode]

  # 仅 VARIANT（数据槽）：
  stats: {
    text_len:      {min, median, max}
    link_density:  {median, max}    # 槽内 a 文本占比
    distinct_ratio: float           # 不同取值数 / 样本数（1.0=每页都不同）
    bearing_tag:   str              # 承载文本的元素 tag
    ancestors:     [str]            # 祖先 tag 链 → allowed_ancestors
  }

  # 仅 ITERATOR（记录列表）：
  item:        TemplateNode         # 项子模板（对齐重复兄弟得到）
  item_count:  {min, median, max}

  # 语义层（LLM 之后填，确定性归纳不填）：
  label:       "useful" | "noise" | null
  field_name:  str | null
}

TemplateTree {
  page_type:       str              # 聚类签名（页型 id）
  sample_count:    int
  url_patterns:    [str]            # 该页型样本 URL 的公共模式
  root:            TemplateNode
  confidence:      float            # 模板整体置信度
  page_required_selectors: [str]    # FIXED 骨架中必现的 CSS 选择器（route/page-shape 断言用）
  data_slots:      [str]            # 所有 VARIANT 的 address（= 差异数据地图）
}
```

### 2.2 两种读法

- **差异数据地图（需求 1）**：`data_slots` 即所有 `VARIANT` + `ITERATOR` 地址。完整性是对齐的副产品——凡跨样本变过的位置都被标成 `VARIANT`。
- **结构契约（需求 2）**：`page_required_selectors`（FIXED 骨架）+ 每个 `VARIANT` 的 `stats` 包络 = 可机械校验的断言来源，直接映射 `docs/g3-final-ai-site-crawler-design.md` §5 的 `html_structure_asserts.field_asserts`（`allowed_ancestors` ← `stats.ancestors`，`min_text_length` ← `stats.text_len.min`，`max_link_density` ← `stats.link_density.max`）。

## 3. 归纳算法（确定性，无 LLM）

输入：同一 apex 的 N 个 HTML 样本（N≥ 触发阈值，文档 §7.1 为 10）。

### 3.1 解析与规范化（selectolax）

- 用 `selectolax`（已安装；无需 lxml）解析为 DOM。
- 规范化：标签小写；丢弃 `script` / `style` / `noscript` / 注释；丢弃易变属性（`style`、`data-*`、内联事件、随机 id 启发式）；折叠空白。
- 得到轻量内部节点：`(tag, classes_frozenset, text, children)`。

### 3.2 节点身份（label）

对齐与寻址的基元是**浅层身份**，不是整棵子树的深度签名（深度签名对可选后代过于脆弱：任一可选后代改变会让其所有祖先签名变化、无法对齐）。

```text
label(node) = tag + 结构性 class tokens
```

class token 分两类：

- **结构性**（小写 css 名，如 `product_main` / `price_color` / `star-rating`）→ 进 label 与 address，锚定对齐；
- **状态/数据性**（词形如 `Three` / `Active`，大小写混合的枚举）→ 不进 label，**折叠进 value 当作数据**（解决"评分等数据编码在 class 上"的情况）；
- 易变/哈希 token（含数字杂串、超长）→ 两边都丢。

### 3.3 页型聚类

- 每页取 root-to-node tag-path 集合作页型指纹；Jaccard ≥ 阈值的归一类；每页型独立归纳一棵树。

### 3.4 多树对齐与合并（核心）

自顶向下按 label 对齐同页型的所有树：

1. 各样本子节点按 `label` 建列（`_columns`）；用 LCS 逐样本折叠成有序列并集（容忍重排、缺失、可选）。
2. **ITERATOR 检测在合并层全局决定**：某 label 在任一样本内重复 ≥ `_ITER_MIN` 次即视为记录列表，并在所有样本一致按 ITERATOR 处理（可变条数/部分缺失的列表也能一致归型）；其全部实例再对齐成 `item` 子模板（DEPTA 部分树对齐）。
3. 单值列递归合并；列在样本中的出现比 = `presence`。
4. 浅层 label 对齐使可选后代只在其所在处变成 OPTIONAL，绝不牵动祖先（实测修复了真实站点把内容容器误拆成多列的问题）。

### 3.5 标注

- `address`：从 root 的路径；兄弟同 tag 用 `:nth-of-type(k)`，保证可被 selectolax `.css()` 选回。
- `stats`（VARIANT）：跨样本文本长度分布、链接密度、`distinct_ratio`、`bearing_tag`、`ancestors` 链。
- `item_count`（ITERATOR）：跨样本项数分布。

### 3.6 置信度

```text
node_conf      = presence * structural_stability
structural_stability = 1 - normalized_align_cost          # 对齐编辑代价越低越稳
template_conf  = weighted_mean(node_conf)
                 * min(1, sample_count / MIN_SAMPLES)      # 样本不足降权
                 * (1 - optional_data_slot_fraction * w)   # OPTIONAL 数据槽过多降权
```

`template_conf < LOW_CONF_THRESHOLD` → 标记 `low_confidence`，**不上线**（这是"本来就错"的拦截点）。

## 4. 强 assert（需求 2）

`assert_page(tree, page) -> AssertResult`：解析新页 → 结构对齐到 `tree`。

### 4.1 三层断言

| 层 | 判定 | 失败状态 |
|---|---|---|
| route / page-shape | 页 root tag 匹配 + 全部 `page_required_selectors`（FIXED 骨架）可选回 | `route_mismatch` |
| slot | 每个非 OPTIONAL 的 VARIANT 在其 `address` 可达，且 `text_len ≥ p_low`、`link_density ≤ p_high`、`ancestors` 链相符 | `drift` |
| iterator | ITERATOR 仍产出 ≥ `item_count.min` 个匹配 `item` 的项 | `drift` |

### 4.2 drift 报告

```text
AssertResult {
  status:   ok | drift | route_mismatch | low_confidence
  drift:    [ {address, kind, reason, observed, expected} ]   # 精确到节点
  extracted: { address -> value }                             # 顺带抽出的槽值
}
```

精确到 `address`，便于按页型/单槽定位与"追加一个修复文件"。

### 4.3 置信度门禁

`tree.confidence < LOW_CONF_THRESHOLD` → 直接 `low_confidence`，要求更多样本或人工，绝不静默上线。

## 5. LLM 工具接口（它是 LLM 可调用的工具）

在 `site_ai` 工具面新增（dict 定义 + executor 分支，复用 `SiteAiToolContext` 的 db/apex/storage）：

- **`induce_page_template(limit?)`** → 拉取该 apex 的成功 HTML capture，跑 §3 归纳，**返回紧致模板树 JSON**（KB 级，不含原始 HTML）。LLM 借此"看结构"而不污染上下文。
- **`assert_page_against_template(capture_id)`** → 对单页跑 §4，返回 drift 报告（运行期/审查期复用）。

**语义边界**：归纳（机械、确定、完整）与语义判定（主观、轻量）彻底分离。LLM 拿到树后只做一件事：给每个 `VARIANT`/`ITERATOR` 标 `label = useful|noise` 并命名 `field_name`（"正文=留，广告/推荐/上下篇/分页 chrome=丢"）。"变化≠数据"这条线只有语义能画。LLM = 本机 codex（`http://127.0.0.1:8317/v1`，responses API）。

## 6. 外部血统

| 部件 | 来源 |
|---|---|
| fixed/variant **树表示** | FiVaTech |
| 多页**对齐** / 项子模板 | tree-edit 对齐 + DEPTA 部分树对齐 |
| 跨页**不变性 + 置信** | EXALG 等价类 |
| ITERATOR/OPTIONAL 的 +/? 基数 | RoadRunner 并集自由文法 |
| 槽位**统计包络**断言 | Great Expectations / Pandera |
| 字段级 selector 重定位（可选恢复） | Robula+ / Scrapling |
| **语义有用性**判定 | LLM（其余方案做不到的那一格） |

## 7. 完整性边界（诚实声明）

完整性是**相对样本集**的：样本里没出现过的形态推不出（信息论下限）。处理方式是**显式化**而非掩盖：URL 模式多样化采样；`OPTIONAL` + `presence` 被标出而非静默丢；需要消歧时主动多抓几页再对齐。原则：宁可低置信报"需要更多样本"，绝不假装确定地漏掉数据。

## 8. 模块结构与实现约束

```text
src/webarchiver/site_ai/template_tree/
  model.py        # TemplateNode/TemplateTree/NodeKind + 紧致 JSON 序列化
  induce.py       # 解析(selectolax)+规范化+签名+聚类+对齐合并+标注+置信
  assertions.py   # assert_page：三层断言 + drift 报告
  tool.py         # induce_page_template / assert_page_against_template 工具定义+执行
```

约束：parser = `selectolax`；纯 stdlib + selectolax，不引重依赖；紧致、无为兼容而生的丑陋分支；TDD，每阶段 `make test` 全绿；LLM 调用不进单测（Makefile 已 `-u WEBARCHIVER_CODEX_PROVIDER_ID`）。

## 9. 实测计划与指标

- **合成 ground-truth**（单测内）：生成已知数据槽 + 注入 drift 的模板页，度量
  - VARIANT **召回**（已知数据槽是否全找到）；
  - **精度**（FIXED chrome 不被误标数据）；
  - **drift 检出**（注入的结构改动是否报在正确 `address`）；
  - **置信门禁**（样本不足 / 噪声多时是否 `low_confidence`）。
- **真实多页实例**：抓取少量同模板真实页（或仓库已有 capture）做脏 HTML 鲁棒性校验。
- **外部基准**：SWDE（Structured Web Data Extraction，124 站 / 8 vertical）为该领域规范基准；条件允许取小切片对比，否则以自建实例为准。

不完美则修正算法本身，不为迁就实现而降低规格。

### 9.1 实测结果（2026-06-03，books.toscrape.com）

6 个真实商品详情页（每页 ~12–17KB）：

- **完整性**：标题 `h1`、价格 `p.price_color`、库存 `p.availability.instock`、评分 `p.star-rating`、正文 `article.product_page > p`（995–1945 字符）、规格表 `table > tr > th/td` 全部命中；nav/header/footer/breadcrumb/icon 全部留在 FIXED（不入数据图）。
- **置信度** 0.995（首版 0.583，经两处修正后达成）。
- **drift**：删除价格元素 → 状态 `drift`，精确定位到 `p.price_color`；clean 页 → `ok` 且顺带抽出 `h1` 等槽值。
- **LLM 闭环**：本机 codex（gpt-5.5 @ `127.0.0.1:8317`）对紧致树打标签准确——`h1=title`、`price_color=price`、`star-rating=rating`、`p=description`、规格表 useful；面包屑/`icon-star`/`sub-header` 及整块"recently viewed"相关推荐 → `noise`。

两处关键修正（已固化为回归测试 `test_real_world_robustness_*`）：

1. 对齐身份从"深度子树签名"改为"浅层 label = tag + 结构性 class"，消除可选后代把内容容器拆成多列、拉低置信度的问题。
2. class token 分流（结构性进 label、状态性如 `Three` 折进 value），把"评分编码在 class"的情况收敛成单个 VARIANT 槽；ITERATOR 检测提升到合并层全局决定，使可变条数列表一致归型。
