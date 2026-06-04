# G3 模板包：HTML 渲染 + 提取 + 存储设计

> 状态：**设计纪要（决定已锁定 2026-06-04，待实现）**。本文把一轮设计讨论逐项固化为方案，作为
> `docs/g3-template-tree-induction-spec.md`（多页归纳）的下一阶段——**渲染 / 提取 / 存储**。
> 最后更新：2026-06-04。§14 为 7 项关键决定的最终记录。
> 现状基线（已存在、本方案在其上扩展）：
> - `src/webarchiver/site_ai/template_tree/`：多页 DOM 对齐 → 标注树（FIXED/VARIANT/ITERATOR/OPTIONAL + stats + LLM 的 label/field_name）。
> - `site_ai/records.py`：`render_records` 通用 `<dl>` 平铺渲染（不消费归纳结构）。
> - `scripts/system/site_script_base.py`：`render_url` 落到 `render_records`；每包仅注入一个 banner。
> - `script_runtime/custom_tables.py`：`ensure_custom_table`（`CREATE TABLE … (id BIGSERIAL PK, 带类型列)`）。
> - `storage/shared.py` + `db/models.py`：内容寻址制品（`content_hash`，xxh3-128，`UniqueConstraint`）。
> - `capture/playwright_capture.py`：渲染后 DOM 抓取；`frontier_revisit_policy.py`：revisit。

---

## 0. 一句话

> 把同模板的多页**当字符串比较**：相同部分塌成**一份带洞的真实 HTML 模板**，变化部分浮成**洞（数据）**。
> 模板每页型存一次、每页只存洞值；**渲染 = 拿值填洞（HTML 模板）**，**提取 = 反向把页面的洞读出来**。
> 一个产物四读：**渲染模板 / 提取器 / drift 契约 / 记录 schema**。这是经典 wrapper induction（RoadRunner / EXALG / FiVaTech）。

---

## 1. 总目标与意图

**目标**
1. 渲染用 HTML（填洞），忠实复现页面（除噪音外）。
2. 提取结构化数据，写入 LLM 可自定义的类型表。
3. 存储最小：模板一份 + 每页差异；**不存 raw HTML**。
4. 解析阶段**不丢任何标签**，唯一被丢的是 **LLM 确认的噪音**。

**意图**
- “模板 = 不变量、洞 = 变量”是 web 抽取的成熟正解；它天然产出真实 HTML，正好满足“渲染用 HTML”。
- “一个产物多读”避免渲染/提取/契约/schema 多份互相漂移。
- 渲染用 HTML 模板（而非 JSON 树重建）是明确选择：更简单、字面可保真、可评审。

---

## 2. 核心产物：带洞的真实 HTML 模板（`template.hbs`）

**意图**：模板既是渲染模板，也是提取锚点、drift 契约、记录 schema。

**实现方案**
- 每页型一个 `template.hbs`：FIXED 部分是**真实 HTML 字面**（标签、结构性 class、保留属性、不变文本、chrome），变化处是洞：
  - VARIANT → `{{field_name}}`（属性型数据落在属性里，如 `class="star-rating {{rating}}"`、`href="{{url}}"`）
  - ITERATOR → `{{#each field}} …项子模板（内部递归挖洞）… {{/each}}`
  - OPTIONAL → `{{#if field}} … {{/if}}`
  - noise → **直接删除**（见 §10.2）
- 同一字段可绑**多个位置**（可见 DOM + JSON-LD + meta），渲染时分发，存储只一份（见 §9）。
- sidecar `template.tree.json`：同一 induced 对象的另一序列化，承载每洞的 `field_name / token 锚点上下文 / :nth-of-type 地址 / kind / stats / type / content_kind / stored|derived`，作**提取定位 + drift 契约 + 类型 schema**。

```hbs
<article class="product_page">
  <h1>{{title}}</h1>
  <p class="price_color">{{price}}</p>
  <svg class="logo">…FIXED 逐字，存一次…</svg>
  <table class="table">{{#each specs}}<tr><th>{{k}}</th><td>{{v}}</td></tr>{{/each}}</table>
  <script type="application/ld+json">{{{ld_json}}}</script>   {{!-- 见 §8 内嵌数据 --}}
</article>
```

---

## 3. 结构计算：token 级 diff（**不是 hash**）

**目标**：在同模板的多页之间，求出“相同部分（模板）”与“变化部分（洞）”。

**意图**
- 核心是“比较字符串求异同”，工具是 **diff / LCS（Myers）**，不是 hash。
- hash 只回答“两段是否完全相同”（判等）+ 充当去重键；它**给不出公共子串/差异位置**，因此**不用于核心比较**。
- 同模板页之间差异小（编辑距离 D 小），Myers 为 O(ND)、接近线性，比较本身无需 hash 加速。
- 直接 diff **原始 HTML 的 token 流** → 公共段是原始字节 → **FIXED 字面字节保真**（避开 selectolax 重序列化的规范化）。

**实现方案**
1. **Tokenize**：把页面词法切成 `标签 / 文本 / 属性` token（轻量词法，保原始字节），diff 落在语义边界，不从标签中间裂开。
2. **两两 diff → 公共/差异**：`diff(A,B)` 得 `[公共段 | A独有 | B独有]`；公共=模板字面，同位差异=洞。
3. **N 路归并**：`tpl=公共(A,B)`，再 `diff(tpl,C)`、`diff(tpl,D)`…（即 RoadRunner match-and-generalize，对应现有按层的 `_lcs_merge`，只是从“按 label”升级为“按 token”）。
4. **迭代器**：在 diff 之上加**重复检测**——某 token 子序列重复 ≥k 次 → `{{#each}}` + 项子模板 + 条数区间（现 `_iter_labels` 按 label 的升级）。
5. **可选块**：只在部分样本出现的段 → `{{#if}}`。
6. **归属由跨页比较决定（不静态硬丢）**：全样本相同 → 结构（FIXED）；有规律地变 → 数据（洞）；每页随机/唯一 → 易变（丢）。**id 与 `data-*` 一律留待跨页测**（`data-price` 规律变=数据；`ember123`/react-id 随机=易变）。只手写一薄层（标签=结构、文本=数据、nonce/hash 明显易变）+ 一个易变判别器（熵 / 字符集 / “是否每页唯一”）；“变化但是垃圾”的最终判断交给 **LLM 噪音标注**（与“易变”同族）。

**hash 的（可选、非核心）位置**：① 跳过“整段完全相同”的区域 / 整页（接 revisit）；② **去重存储键**（FIXED 子树/资产/script 内容寻址，“相同存一份”）。仅判等与做键，**绝不用于找异同**。`stm`（O(n²)、当前未用于合并）退役。

---

## 4. 数据提取

**目标**：把一页变成一条记录（field_name → 值）。

**意图**：提取与归纳**同一引擎**——归纳=多页对齐找模板，提取=单页对模板锚点匹配。

**实现方案（已定：token 锚点匹配为主）**
- **token 锚点匹配为主路**：把新页 token 流匹配模板里的**固定字面锚点**，取锚点之间洞里的值。锚点 = 模板中**长而独特的固定字面串**。
- **兜底 = 锚点重同步（resync）**：某固定锚点在页面中找不到时，跳到**下一个能找到的锚点**重新同步，其间的洞标为缺失（而非吞掉后文）。这取代了早期设想的”树 `_resolve` 兜底”——浅层树已退役，resync 更贴合 token 引擎。
- noise 槽**不抽**（精度/召回收益）。
- 取数路径：默认纯 HTTP fetch；失步/大量洞缺失（数据缺失=JS 渲染）→ 升级 Playwright（§11）。
- **失步风险（诚实）**：token 锚点对”页面中段插入意外结构”敏感，依赖固定字面够独特；resync 缓解，仍以归纳期评审 + drift 报告兜底。

---

## 5. 渲染（render = HTML）

**目标**：用 HTML 模板填洞，忠实复现页面。

**实现方案**
- `render(template_hbs, record)` = Handlebars/Mustache 填洞（如 `chevron`），**无 JSON 树 walk**。
- 派生字段在此计算（§9）。富内联槽用 `{{{ }}}`（§10.3）。
- 取代 `render_records` 通用平铺；**无模板 / 低置信** → 回退旧 `render_records`（纯增量、可降级）。
- 视觉素材（CSS/图片/字体）靠主线一内容寻址资产被模板引用（§12）。

---

## 6. 存储模型（无 raw；模板一份 + 每页 diff）

**目标**：最小存储 + 结构化 + 可去重。

**意图**：完美保存=存 raw 字节（见 §12）；我们选结构化层，用“模板一份 + 每页差异”换取 10¹¹ 量级的存储。

**实现方案**
- **每页型（归纳一次、可 git diff）**：`template.hbs` + `template.tree.json`（+ 可选 `schema.sql` 列类型投影）。
- **每 capture（10¹¹）**：只存 `record`（field_name→值，iterator→子记录）+ provenance（url、fetched_at、render_engine=http|playwright、template_version）。**无 raw、无每页 DOM、无每页模板**。
- 任一历史页 = `render(该页型模板, 该页 record)`。
- 长尾对不齐模板的页：退化为**每页结构化存**（单棵 token 模板，不去重），仍不存 raw；低置信不上线。
- **数据型式自定义 + 自定义表**：现有 `ensure_custom_table` + `StoragePolicy` 已支持。新方案让**树的 useful field_name + 类型驱动建表**（field_name→列；类型由 LLM 标或推断）。嵌套/迭代器 → 子表（FK）或 JSON 列。
- **存储策略完全由 LLM 决定（已定）**：**append vs upsert、一页一条 vs 一页多条、是否需要身份键（key_fields）/ UNIQUE、保留/压缩**——都由 LLM 在生成包时按站点/页型选，落进 `StoragePolicy`。一页一条 → URL 即身份（无 key_fields）；一页多条（列表/迭代器抽多条）→ LLM 声明页内键。useful field_name 即 record schema（与既有 `extraction_spec` 并存，后者为后续清理项）。

---

## 7. 取消 `_DROP_TAGS`：只丢噪音

**目标**：解析阶段不丢任何标签；唯一被丢的是 LLM 确认的噪音。

**意图**：把“丢弃”从**语法层（按标签）**移到**语义+统计层**。顺带让内联 SVG/style/script 进模板，消除保真缺口。

**实现方案**
- 删除 `induce.py:33` 的 `_DROP_TAGS`，全部标签进对齐。
- 分类落点：恒定→FIXED（存一次）；变化有值→VARIANT/内嵌数据（因式分解）；变化无值（nonce 等）→ 跨页测判易变丢弃 / LLM 标 noise。
- 配套 §3.6 的“跨页比较定归属 + 易变判别器”，避免易变垃圾污染对齐。

---

## 8. script 与内嵌数据

**目标**：script 不再特殊丢弃——恒定存一份、变化只存变化部分；内嵌结构化数据特殊处理且**可持续追加**。

**意图**：script 多为“恒定代码 + 内嵌数据”；把模板/diff 思路**下沉一层**到 script 内部即可。

**实现方案**
- **恒定 script** → FIXED：内联存一次；外链 `src` → 内容寻址全站一份。
- **变化 script** → 在**内容级**再对齐（不是当不透明 blob）：
  - 命中**内嵌数据 handler** → 解析后对 **JSON 树**做同一套归纳（常量骨架一次 + 每页值），且值并入记录/类型表（内嵌数据与 DOM 数据统一）。
  - 否则 → 对 script 文本做 token diff（常量代码一份 + 变化字面量每页）。
- **可追加的 handler 注册表**：有序 `(detect, parse)` 列表（`ld+json` / `__NEXT_DATA__` / `__INITIAL_STATE__` / microdata / … / 兜底 `generic-json`）。新格式 = append 一个 handler，不动核心；重新归纳才启用。
- **意义**：这让 script 的**字节/结构**得到无损、去重、无每页 raw 的保存（缩小 §12 的不可能性，仅剩“行为”不可保）。

---

## 9. 派生字段 / 相等字段只存一份

**目标**：相关/相等的数据只存一份，渲染时还原。

**意图**：恒等是平凡情形（`B=A`），一般情形是 `B=f(A)`（如 href 由 id 按规则得出）。

**实现方案**
- 每洞标 **stored** 或 **derived(from:[字段], fn:\<LLM 纯函数\>)**；提取只写 stored，渲染时算 derived 填洞。
- 一字段绑多位置（§2）= 同一值渲染到多处、存一份。
- **校验合一**：归纳期 + 运行期同一个 `validate(rule, A, observed_B)`（与 `assert_page` 同构，两调用点）。
- **容差可配**：`exact / normalized / numeric±ε / regex / llm_equivalent`，按字段需求选；**失败处置（通知）由 LLM/spec 定**（`hard_fail / fallback_store / warn / re_derive`）。
- **保真权衡**：匹配越松，越可能丢原值——必须保真的字段用 exact 或直接 stored；可容忍的才放松。

---

## 10. 四个落地决定（已定 2026-06-04）

### 10.1 洞标识
**决定**：`.hbs` 写 `{{field_name}}`；**field_name 冻结为持久键**（改名=显式迁移），address 进 sidecar 作提取定位。**不**引入 `slot_id` 间接层。底线：存数据用的键不因重打标而隐式变。

### 10.2 噪音处置
**决定**：**直接硬删**——noise 节点不进模板、不抽取，不做 `{{#if}}` 默认关。删除在 `template.hbs` diff 里可评审。**代价（明示）**：无 raw 下硬删**不可逆**，LLM 误标 = 该内容彻底丢失；靠归纳期人工评审 diff + 置信门控把关。

### 10.3 富内联 HTML 槽
**决定**：**允许** sanitize 后的 `{{{f}}}` blob。逐槽 `content_kind`（由 LLM 标）：atomic→`{{f}}` 转义；rich_html→**sanitize 后** `{{{f}}}` blob（强制剥 `<script>`/`on*=`/`javascript:`，XSS 防御）；repeating→`{{#each}}`。子模板只给可稳定对齐的真结构，不强加给自由散文。

### 10.4 保真地板（**无需白名单**）
**结论**：因为 §3 对 **raw HTML 做 token diff**，FIXED 公共段就是**原始字节**——恒定的内联 chrome（SVG logo、内联 `<style>`/critical CSS、`<head>` 要素）**自动逐字进模板**（迭代器/嵌套内的恒定 chrome 同理）。所以**不需要**“规范化地板 + 逐字白名单”那套。
**实现**：FIXED = 字节保真，自动覆盖内联 chrome。**外部**资源（CSS/图片/字体）走主线一内容寻址资产被引用——这属“资产归档范围”（§7/§11），不是模板白名单。大块内联 SVG/CSS 可选**内容寻址去重**（纯存储优化，与保真无关）。前提：恒定 boilerplate 在样本间字节一致（常态）；服务器随机化空白时退化为 §3 的 diff 粒度选择（字节 vs 归一化 token），仍非白名单。

---

## 11. 与三主线的关系

- **主线三（site_ai）**：N.py 的 `discover_urls`（发现 url 函数）/ `receive_url`（接收 url 函数）+ 归纳/提取/渲染逻辑。
- **主线二（frontier 调度）**：发现的 URL（含 css/js/img）入 frontier，统一调度/优先级/seen/revisit；“默认 URL 表”=这里。**单一确定性属主 + 全局 seen 去重**，防环/防重复抓。
- **主线一（网页保存）**：fetch + 内容寻址存储 + revisit 去重；资产字节归档于此。
- 按 content-type 分叉：HTML→全流程；CSS→抓存 + 解析 `url()/@import` 再发现；JS/图片/字体→纯抓存。
- **资产抓取范围（已定）**：全部子资源**可**抓；**具体抓哪些由 N.py 的发现 url 函数决定**（喂主线二），即把范围/噪音判断用到子资源上。
- 政策（主线三决定抓什么/留什么/怎么分类）与机制（主线一抓存、主线二调度）分层。

---

## 12. 保真边界（诚实声明）

- **完美保存=raw 字节（WARC）**；我们选**不存 raw**，因此放弃 wire-byte 级整页还原。三者“完美 / 结构化 / 无 raw”任意二者可得，三者不可兼得。
- **script 行为不可保**：JS 是程序非数据，运行结果依赖 live API/时间/随机/服务端状态；只能保**字节/结构**（§8），要行为须**抓取时渲染**（§11 的 Playwright 兜底）。
- **FIXED 字节保真**：token diff on raw HTML 使 FIXED 公共段=原始字节，**恒定内联 chrome（svg/style/head）逐字保留，无需白名单**。整页仍非 wire-byte，但被去的只有 **noise（故意）+ 易变垃圾（故意）+ 未归档的外部资产 + JS 行为**——**没有“内联 chrome 丢失”这一项**。
- **完整性相对样本**（承 induction spec §7）：样本没出现的形态推不出 → 显式 OPTIONAL/低置信，不静默漏。
- **硬删不可逆**（§10.2）：无 raw 下 LLM 误标 noise = 永久丢失；以归纳期评审 diff 为闸。
- **提取失步风险**（§4）：token 锚点靠固定字面重同步——锚点找不到则 **resync 到下一个能找到的锚点**；归纳期评审 + drift 报告兜底。

---

## 13. 对现有代码的改动映射（实现指引）

| 项 | 改动 |
|---|---|
| `induce.py:33` `_DROP_TAGS` | **删除**（§7） |
| 比较核心 | 新增 token 级 diff/LCS；`_lcs_merge` 由“按 label”升级“按 token”；`stm` 退役（§3） |
| 迭代器 | 重复检测取代/补充 `_iter_labels` 按 label（§3.4） |
| 归属/易变 | 跨页测定归属 + 易变判别器；`_classify` 的 hashy 过滤扩到 id/data-*（§3.6） |
| 节点内容 | 归纳期**保留文本/属性**（现仅留 stats，内容被丢）；FIXED 常量文本必留（渲染脚手架） |
| 模板产出 | 新增 `compile_template(tree) -> template.hbs` + sidecar `template.tree.json`（每洞带 field_name + token 锚点 + 地址）（§2） |
| 提取 | **token 锚点匹配 + resync 兜底**（与 §3 同引擎，`extract.py`）；`assert_page` 同走 extract（§4） |
| 渲染 | `render_tree`/Handlebars 取代 `render_records` 通用平铺；无树回退（§5） |
| 内嵌数据 | handler 注册表 + JSON 树对齐（§8） |
| 存储 | template.hbs + sidecar + record；custom tables via `ensure_custom_table`；**无 raw**；**存储策略由 LLM 决定**（append/upsert/一页一·多条/key_fields/保留）（§6） |
| 去重 | 内容寻址（已有 xxh3）用于 FIXED 子树/资产/script（§3 可选层、§8） |
| 派生 | derived(from,fn) + 合一校验（与 `assert_page` 同构）（§9） |
| 资产 | 发现 url 函数决定抓取范围（主线二）（§11） |

原则：尽量**增量、非重写**——归纳引擎与 `assert_page` 基本沿用，新增“token 比较 + 模板编译 + 内嵌 handler + 渲染器”。

---

## 14. 决定记录（2026-06-04 全部敲定）

1. **洞标识** → `{{field_name}}`，**field_name 冻结**为持久键（无 `slot_id`），address 进 sidecar（§10.1）。
2. **噪音** → **直接硬删**（无 `{{#if}}` 默认关）；代价：无 raw 下不可逆，靠归纳期评审 diff 把关（§10.2、§12）。
3. **富内联** → **允许** sanitize 后的 `{{{html}}}` blob，content_kind 由 LLM 标（§10.3）。
4. **存储策略** → **完全由 LLM 决定**：append/upsert、一页一条/多条、身份键（key_fields）、保留/压缩，皆按页型选（§6）。
5. **提取机制** → **token 锚点匹配**（与 §3 同引擎）；树 `_resolve` 兜底（§4）。
6. **结构/数据/易变归属** → **留待跨页测**（常量=结构、规律变=数据、随机变=易变）；id/`data-*` 不静态丢（§3.6）。
7. **外部资产** → **全部可抓**，具体抓哪些由 N.py 的**发现 url 函数**决定（主线二）（§7/§11）。

> 仍开放（实现期再定的工程细节，非方向性）：token 锚点的“独特度”阈值与失步重同步策略；易变判别器的具体熵/字符集规则；LLM 存储策略的声明 schema 形态。

---

## 15. 实现状态（2026-06-04 已落地）

引擎与包级集成已实现，全量 `make test` 绿。模块映射：

| 模块 | 职责 | § |
|---|---|---|
| `template_tree/lex.py` | 字节保真 token 化（不丢标签） | §3/§7 |
| `template_tree/induce.py` | token diff + N 路归并 + 迭代器/可选 + 归属 | §3 |
| `template_tree/model.py` | Template/Hole；to_hbs / sidecar / to_dict·from_dict / prune | §2/§6/§10.2 |
| `template_tree/extract.py` | 锚点切分 + resync + 内嵌 JSON 折叠 | §4/§8 |
| `template_tree/render.py` | 填洞 + sanitize | §5/§10.3 |
| `template_tree/derive.py` | 派生 + 合一校验 + 失败处置策略 | §9 |
| `template_tree/embedded.py` | 可追加内嵌数据注册表 + JSON 对齐 | §8 |
| `template_tree/safety.py` | sanitize + 易变判别器 | §10.3/§3.6 |
| `template_tree/labels.py` | apply_labels：消费 LLM 决策（改名/删噪/派生/content_kind） | §8/§9/§10 |
| `template_tree/store.py` | 内容寻址 dedup（content_key / ContentStore） | §13 |
| `template_tree/assertions.py` | 逐字段 drift | §4 |
| `template_tree/tool.py` | LLM 数据前置视图 + extract/render/compile 工具 | §2/§5 |
| `site_ai/discovery.py` + `SiteScript.discover_urls/receive_url` + 模板绑定 | 发现/接收 url + content-type 分叉 | §11 |
| `site_packages._persist_render_template` + `SiteScript._render_rows/_wrapper_template` | 持久化 `contracts/template.json` + render_url 切 wrapper（无模板回退） | §5/§6 |

**边界（LLM/网络/跨子系统，按约定不入单测；机制均已就绪、留接线）**：实际 LLM 打标推理（`apply_labels` 消费其输出）；frontier 调度内部（主线二既有）；把 `ContentStore` 接到既有 xxh3 制品后端做跨包去重；`extraction_spec` 物理删除（field_name schema 已并存）。

---

## 外部血统

| 部件 | 来源 |
|---|---|
| 模板=不变量、洞=变量；多页比较 | RoadRunner（union-free 文法 / match-and-generalize）、EXALG（等价类） |
| fixed/variant 表示 | FiVaTech |
| 迭代器 / 项子模板 | DEPTA 部分树对齐、RoadRunner +/? 基数 |
| 字符串求异同 | LCS / Myers diff；锚定（Patience/Histogram diff） |
| 槽统计包络断言 | Great Expectations / Pandera（沿用 induction spec） |
| 内容寻址去重 | 既有 `storage/`（xxh3-128） |
| HTML 模板渲染 | Handlebars / Mustache（如 `chevron`） |
| 语义有用性 / 噪音判定 | LLM（其余方案做不到的那格） |
