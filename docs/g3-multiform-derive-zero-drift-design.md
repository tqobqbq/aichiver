# G3 多形态匹配、派生关系与零漂移治理 —— 讨论决议与修改方案

状态:设计决议记录 v1(2026-07-05/06 讨论;代码事实全部经主循环直读核对,文中 file:line 均为当日现状)
关系:**补充** `g3-codec-html-template-design.md` v4(深化其 D3 volatile、D4 严格度、D6 跨值关系,并新增"多形态匹配"特性);不取代任何既有规格。
相关:属性全量比对与路径级漂移(batch-1,见 codec 评估决议)、规范形分阶段方案(2026-07-05 决议)与本文并行不冲突,衔接见 §7。

---

## 0. 需求与决议(用户原始指令,BINDING)

| # | 需求/指令 |
|---|---|
| U1 | 质疑:volatile 的两个特判(熵/token 启发式 + URL 形排除)是否必要?能否只用普通的跨页变化/不变来判断? |
| U2 | 解释:"可选标签 / tbody 等价"是什么意思? |
| U3 | **不要有漂移率之类的概念,对漂移零容忍**;任何漂移都是二元事件,不做比例、阈值、打分 |
| U4 | **出现漂移就把所有信息(包括漂移信息)交给 LLM**,由 LLM 判断是否改变路由和模板 |
| U5 | **codec.html 只新增不修改**(append-only):变更 = 新增编号产物 + 路由重指向,旧产物永久留盘 |
| U6 | **功能一(多形态)**:同一网址可能有不同页形;或一个 DOM 区域有多种形态,需匹配其一;不同形态提取的数据也可能不同 |
| U7 | **功能二(确定性关系)**:提取的数据间可能有确定性关系(如两字段恒等、字段可由其他字段组合生成),由 LLM 发掘,用于**减少提取和存储的数据量**,同时必须 assert 该关系未漂移 |
| U8 | U7 的实现位置之问:在 codec.html 提取时自动 assert 并提交更少数据给 python,还是提取后在 python 中实现? |
| U9 | **澄清(2026-07-06)**:不需要 `number_add` 这类具体算子——`A+B=C` 只是举例。要的是**通用能力**:某些字段可由另一些字段经任意确定性函数组合生成,并可在模板中断言该组合关系;**不预铺具体算子**,词汇按真实需要增量扩展 |

---

## 1. U1:volatile 两个特判是否必要

### 1.1 结论

**volatile 这个标记(语义)必要;两个特判(启发式)不必要作为引擎决策,降级为交给 LLM 的证据。**

跨页变化/不变只能做出二元裁决:恒定 → FIXED 字面量,变化 → 洞。而 volatile 是**第三种语义**,回答的不是"变不变"而是"变化的值有没有业务价值":标题、价格是变化且有价值(存储);CSRF token、nonce、时间戳是变化且无价值(不存,但形状要断言)。价值判断无法从方差推出,所以三态本身不可约减(即 v4 规格的 D3)。

但**判断哪个洞该标 volatile**是价值判断,按本项目哲学(LLM 只在起草/修复期介入、运行时全确定)应归 LLM。两个启发式目前只是归纳期的**提议器**,不是运行时法律——降级为提示对运行时零影响。

### 1.2 代码事实

volatile 的运行时语义(引擎法律,保留):

- 值**不写入 record**、渲染为空:`extract.py:487-490`(原子洞)与 `:438-442`(rich_html 洞);`render.py:65-66,102-103`;
- **形状断言**:`VolatilePlan`(`plan.py:72-104`)对 number 断 range/digits、对 string 断长度/字符集,违反产出 `DriftItem(kind="volatile", "volatile_shape_mismatch")`(`extract.py:614` 起 `_assert_volatile`)→ 进入 drift 集合(`extract.py:189`)→ 零容忍冻结;
- 从 JSON 载体投影目标中排除(`plan.py:315`);
- 原始字节仍写入残差(`extract.py:496-497` 与 `:442` `state.op(rstart, rstart, raw)`)——**存档不失真,断言容忍 ≠ 归档失真**。

两个启发式(归纳期提议器,唯一设置点):

- `induce.py:429`:`volatile=_is_volatile_values(vals)` ——归纳造洞时一次性提议;
- `induce.py:559-563` `_is_volatile_values` = `_URLISH` 排除(URL 形数据永不提议 volatile)+ `safety.is_volatile`(≥3 个各不相同、无空白的 `[A-Za-z0-9_\-+/=.:]{10,}` token,且(含字母又含数字)或熵 > 3.2);
- `model.py:32` 注释即立场:"induction *proposes*, never drops"——提议,从不删除内容;
- LLM 视图:`tool.py:174-200` `_role_hint` 已把 volatile 作为 role 呈现在 region digest 里,且每洞带 samples。

### 1.3 修改方案 A(小)

1. **引擎零改动**(extract/render/plan 的 volatile 语义原样)。
2. `tool.py` 的 region digest 为被提议 volatile 的洞附**证据字段**,如 `volatile_evidence: {distinct: n, alpha_digit: bool, entropy: 3.4, urlish: false}`(数据源即 `safety.py` 判据的中间量),LLM 据此决定保留、去除或收紧 VolatilePlan 形状;digest 语义从"已定案"改为"建议 + 证据"。
3. 文档化裁定:启发式**只出现在归纳/工具层**,永不出现在提取路径;未来任何"该不该 volatile"的分歧一律由 LLM 在起草/修复期用证据裁决。
4. 测试:含 CSRF 样本归纳 → digest 含 volatile_evidence;人工去掉 volatile 标记后 `assert_codec` 行为符合预期(值转为存储、形状断言消失)。

---

## 2. U2:"可选标签 / tbody 等价"释义

HTML 规范允许**省略部分标签,解析器自动补全**,因此字节不同的源码可产生完全相同的 DOM:

- `<table><tr><td>x</td></tr></table>` —— 树构建阶段自动插入 `<tbody>`,与显式写 `<table><tbody><tr>…</tbody></table>` 的 DOM 完全一致;
- 结束标签可省略:`<ul><li>a<li>b</ul>` ≡ `<ul><li>a</li><li>b</li></ul>`;同类还有 `</p>`、`</td>`、`</option>` 等。

若断言层要容忍这种等价,必须实现 HTML5 树构建的插入规则(insertion modes),远超 token 流引擎;且同一站点服务端渲染是确定的,几乎不会在"写不写 tbody"上抖动。故规范形分阶段方案将其列为 **Phase D:很可能永不实施**——只有真实漂移证据(某站点确实在这类形态间抖动)出现时才重新评估。届时的处理也优先走"drift → 冻结 → LLM 判断 → 新增 codec"回路而非引擎容忍。

---

## 3. U3/U4/U5:零容忍、全量证据交 LLM、只增不改 —— 现状与差距

### 3.1 已经是现行法律的部分(无需改)

**零容忍(U3)已强制**:

- 状态判定纯二元:`extract.py:187-193` —— drift kind ∈ {anchor, iterator, json, equal, route, volatile, derive} 任一出现即 `drift`;槽位缺失即 `extract_incomplete`;否则 `ok`。**无比率、无阈值、无打分**(v4 规格 D4 已废除 0.6 置信度闸门;`_K_MISS=4` 是止损保险丝兼 route_mismatch 分类器,非检测阈值);
- 生产链 fail-closed:每次 capture 强制 `assert_extract`(`execution_assertions.py:95`),`assert_codec_result`(`:214-235`)对 route_mismatch/drift 抛 `structure_assert_fail`、对 extract_incomplete 抛 `record_assert_fail` → `execution.py:199` `freeze_package_for_failure` 冻结包 + `_pause_apex` 暂停站点;
- `quality` / `residual_breakdown` **只是证据**:唯一消费点 `execution.py:293` 把 `codec_quality` 附在 record 上,不参与任何门控。

**只增不改(U5)已强制**:

- `package_promotion.py:68-69`:promote 遇到已存在且字节不同的编号产物(`N.py`/`N.codec.html`)直接拒绝(`refusing to overwrite immutable crawler artifact`);
- "修改" 的合法路径 = 新增编号产物 + `supersedes` 血缘(`package_crawlers.py:33-58` `normalize_crawler_supersedes`)+ manifest 合并时旧 crawler 翻 `active:False`、新 crawler `active:True`(`package_promotion.py:88-103`);
- 编号双射门:`N.py` ↔ `N.codec.html` 严格一一对应(`package_crawlers.py:69-78`),promote 前 round-trip 样本门(`:91-104`,status ok 且掩码字节级还原)。

### 3.2 差距:证据链三重截断(违反 U4)

失败证据到 LLM 的实际路径与每一跳的损失:

```
extract 产出全量 DriftItem 列表
  → evidence["drift"] = drift[:5]                      (execution_assertions.py:192, 220 —— 截 5 条)
  → compact_failure_evidence                            (trial_governance.py:162-179)
      message[:300], raw_html_included: False
      evidence 经 _compact_mapping                      (trial_governance.py:232-243)
        字符串截 300;列表截前 10 项且每项 str()[:120]   ← drift 结构在此被拍平成 120 字符碎片
  → package.failure_summary_json
  → rewrite_context(profile site-ai-rewrite-context-v1) (generation_payloads.py:16-28) → LLM
```

即:修复 LLM 实际收到的是"前 5 条漂移的前 120 个字符 + 无原始页面引用"。这与 U4"把**所有信息**交给 LLM"直接冲突——修复回路的输入质量是整个自治闭环的上限。

### 3.3 修改方案 B:证据全量化(最高优先)

1. **drift 不截断且保持结构化**:`assert_codec_structure` / `assert_codec_result` 的 evidence 携带全量 `[d.to_json() for d in result.drift]`。体积保险丝(防极端页):超过约 200 条时全量落盘到包目录 `reviews/failure-<trial_id>.json`,evidence 内联前 50 条 + `drift_ref`(文件路径)+ 总数——**保险丝只决定"放在哪",不决定"给不给"**,LLM 永远可达全量。
2. **evidence 增加 capture 引用**:`{capture_kind, capture_id, artifact_id}` —— `assert_codec_capture`(`execution_assertions.py:64-97`)调用处三值齐备,顺手带上。`raw_html_included` 保持 `False`(不内联 HTML),LLM 修复 agent 按 `artifact_id` 用既有工具拉取原始页面字节。"全量"以**引用可达**方式兑现,兼顾 token 与完整性。
3. **`_compact_mapping` 结构保真**:对 `drift`、`capture`、`residual_breakdown` 等白名单键直通(不 str 化、不砍列表);其余键维持现有压缩。或等价地:只截字符串值、不截列表长度与 dict 结构。
4. `rewrite_context` 无需改动(透传 failure_summary)。
5. 测试:构造 7 条漂移的失败 → `failure_summary_json` 含 7 条完整结构化 DriftItem + 可解析的 artifact 引用;>200 条时 sidecar 文件存在且内容全量。

**U4 的"是否改变路由和模板"判断**:所需的分类信息(route_mismatch vs 字段级 drift kind)引擎已经产出,方案 B 落地后即原样到达 LLM;`next_action`(`regenerate_package` / 达到 `MAX_REWRITE_FAILURES=5` 后 `review_failure`,`trial_governance.py:164`)机制保持不变。

---

## 4. U6 功能一:多形态匹配 —— 现状:**未实现**;方案 C + D

### 4.1 现状核查

- **页级**:一个 URL 经包内 `router.py` 的 `route_url(url)` 路由到**恰好一个**编号脚本(`execution.py:211-239`);`assert_route_resolved` 只校验非空(`runtime_assertions.py:39-42`);无任何多 codec 尝试;历史验收门同样单路由(`historical_acceptance.py:193-220`)。`unrouted` 在 `extract.py:53` 声明但引擎从不产生,仅作为异常 evidence 里的状态字符串出现。
- **区域级**:`Hole.kind ∈ {var, iter, opt, scope, embedded}`(`model.py:20`),没有"多选一"。
- **但两块地基已存在**:①归纳器本来就按页形聚类——`induce(samples)` 返回 `list[Template]`(每聚类一个 page_type),`tool.py:23-35` 的 `induce_page_codec` 只是挑一个返回并报告 `page_type_count`;②`opt` 洞已实现 **fork-试探-合并** 原语(`extract.py:422-434`:`state.fork()` 试提取,成功才 `state.merge(child)`)——oneof 正是它的推广(opt ≡ arms=[body, 空] 的 oneof)。

### 4.2 方案 C:页级多形态(router 候选列表 + unrouted 激活)

**设计**:router 语义从"唯一真理"改为"有序候选";真理 = codec 根锚匹配。

1. `router.py` 的 `route_url(url)` 允许返回 `str`(现状,兼容)或 `list[str]`(有序候选,LLM 起草时为已知多页形的 URL 模式显式声明,如 `return ["1.py", "3.py"]`)。可读、可审计、全确定,不引入打分。
2. 执行层(`execution.py` `route_package_script` + `store_site_ai_result`):按序执行候选——首选脚本 capture 后 `assert_codec_capture`;若结果为 **route_mismatch**(根锚缺失 / K 连miss,即"页不是这个形",区别于字段级 drift),对下一候选的 codec 就同一 HTML 纯内存 `assert_extract` 试探(plan 已按内容哈希缓存,`plan.py:193-236`,每候选一遍 O(n));第一个 `status == "ok"` 的候选胜出,以其 script_id 记账,record 记 `_codec_route`。
   - **裁定**:只有 route_mismatch 触发降级尝试;字段级 drift **不**触发(那是"页形对但模板过期",必须冻结修复,试别的 codec 只会掩盖漂移——违反零容忍)。
3. 候选全部 route_mismatch → 状态 **`unrouted`**(激活 `extract.py:53` 的保留字)→ 冻结,evidence 含每个候选 codec 的 lead-anchor 失败摘要(接方案 B 全量证据)→ LLM 判断:是**新增页形**(起草新 `M.codec.html` + `M.py`、router 加候选——纯 append-only,U5 天然满足)还是**改路由**(仅新 router 版本)。
4. 监控:非首选候选命中记入 quality 证据(仅证据,不门控)——这是"站点页形分布变化"的免费信号。
5. 测试:双页形站点(列表页 A/B 版式)→ B 版 URL 由候选 2 命中且 round-trip 还原;三形页 → unrouted 冻结 + 双候选失败证据;单 str 返回值向后兼容。

### 4.3 方案 D:区域级 oneof 洞

**设计**(对 `opt`/`iter` 的最小推广,不引入新架构):

1. **模型**(`model.py`):`Hole` 增 `arms: list[tuple[str, "Template"]] | None = None`,`kind` 增值 `"oneof"`(约 3 行,与 `item`/`body` 并列)。
2. **codec.html 语法**(`codec.py` `_emit`/`_build` 各加一分支,对称于 `{{#each}}`/`{{#if}}`,`codec.py:57-60`):

   ```html
   {{#oneof price_block}}
     {{#form normal}}<span class="price">{{price}}</span>{{/form}}
     {{#form sale}}<span class="sale"><del>{{price_was}}</del>{{price_now}}</span>{{/form}}
   {{/oneof}}
   ```

   config `holes` 里该洞记录 arm 名序列;arm 内字段照常登记(路径前缀 `price_block/normal/…`)。
3. **提取**(`extract.py` 分派链 `:410` 一带加 `elif p.kind == "oneof"`):按声明序对每个 arm 执行 `child = state.fork()`,以**独立的 sub_drift 缓冲**调 `_extract(arm.parts, child, pos, nb, sub_drift, …)`;**胜出判据 = routed 且 sub_drift 为空且必填槽位齐**(该 arm 视角 status==ok);首胜即 `state.merge(child)`,`record[p.field] = {"form": arm_name, **sub}`;右边界 `nb` 沿用既有"后继字面量锚"机制(`extract.py:713`)。
   - **全败** → `DriftItem(name, "oneof", "no_form_matched", observed=<各 arm 失败首因>)`,并把 `"oneof"` 加入 `extract.py:189` 的 drift kind 集合 → 零容忍冻结,证据全量交 LLM(接方案 B)。
   - **语义裁定**:落选 arm 的 sub_drift **不进全局 drift**——试探≠断言;oneof 是显式声明的合法多形态,匹配其一即无漂移,与 U3 不冲突。只有全败才产生(一条)漂移。
4. **不同形态提取不同数据**(U6 后半):record 天然以嵌套 dict + `form` 判别符承载 arm 专属字段;`meta.record_schema`(自由 JSON,`codec.py:140-152` 白名单已含)加 `oneof_forms` 描述各 arm 字段集,DB 无需变更。
5. **渲染**(`render.py` 加对称分支):按 `record[field]["form"]` 选 arm 渲染其子模板——残差/回填机制照旧。
6. **plan 编译**(`plan.py`):预编译各 arm 的 lead anchor,提取时先 lead 预筛再 fork(纯性能优化,语义不变)。
7. **LLM 发现路径**:归纳期对齐失败的区域今天退化为粗粒度 `rich_html` 洞(既有行为);增强 region digest,为此类洞标 `alignment_conflict: true` 并附各页样本片段 → LLM 在起草期判断是否改写为 oneof。**运行时零 LLM**,与哲学一致。
8. 测试:双 form 区域两类样本页均 ok 且掩码字节还原;第三形态页 → oneof drift → 冻结证据含各 arm 失败首因;嵌套用例(oneof 内含 iter;iter item 内含 oneof);`{{#form}}` 转义与 round-trip(`to_codec_html`↔`from_codec_html` 幂等)。

---

## 5. U7/U8/U9 功能二:确定性关系 —— 现状:**已基本建成,且已在正确位置**

### 5.1 现状全景(即 v4 规格 D6 的落地)

- **封闭 S 表达式词汇,无 eval**(`derive.py`,270 行):`_VOCAB` = eq / identity / lower / upper / strip / concat / slugify / substr / number / number_format / date_format / url_join / json_get,带 `_ARITY` 校验,`compile_spec` 编译为纯 `record→str` 可调用;
- **提取时单遍断言**:原子洞分派序为 default → derive → volatile → 存储(`extract.py:481-492`),derive 洞取观察值与由 record 计算的期望值比对(`_assert_derived`,`extract.py:614-673`;match ∈ exact / normalized / numeric(±eps) / regex;失败策略 ∈ hard_fail / fallback_store / warn / re_derive;默认 exact + hard_fail → `DriftItem(kind="derive")` → 零容忍冻结);
- **派生值不提取、不存储**:`model.py:40`(`stored` = 无 derive 且非 default);**渲染时由 record 重算还原字节**(`render.py:68-72,105`;`plan.py:107-114` `DerivePlan.evaluate`);
- **跨字段恒等断言**:`meta.record_asserts` 的 `{"assert": "equal", "fields": [...], "tol": ...}`(`extract.py:196-219` `_check_relations`,`plan.py:116-121`)——只断言不减量;**减量**用 derive:重复出现点标 `(identity source_field)` 即"不存、断相等、渲染再生"。

### 5.2 U9 澄清的采纳:不加 number_add,词汇按需治理

**裁定**:通用能力(字段 = 其他字段的确定性函数组合,模板内断言,减少提取/存储)**已由"封闭词汇 + 任意组合嵌套"完整表达**;当前词汇覆盖字符串/URL/日期/数字格式类关系。遇到不可表达的关系时的**扩展协议**:

1. LLM 在起草/修复期发现关系但词汇不够 → 在产出物 notes 里提议新算子(名称、arity、纯函数语义、样例);
2. 人审后在 `derive.py` 增加一个纯函数 + `_ARITY` 项 + 单测(每个算子约 5-10 行);
3. **不预铺算子**(遵守简化令):`number_add` 等待第一个真实站点需要它时再进词汇——本讨论明确不现在添加。

词汇的封闭性是安全边界(无 eval、可静态校验、可穷举测试),增量扩展不破坏它。

### 5.3 U8 位置裁定:in-codec(现状即答案)

**提取时在 codec 内自动 assert 并提交更少数据给 python,优于提取后在 python 实现**,理由:

1. **共置上下文**:断言在锚点切分的同一遍内完成,失败自带洞路径与页面位置,python 后置只剩"值不等";
2. **最早减量**:派生值根本不进 record——不提取、不传输、不存储;后置方案必须先存再删;
3. **渲染必须同点重算**:字节级重建要求渲染端用同一 DerivePlan 从 record 再生派生字节(`render.py:68-72`),python 后置会把这段逻辑与断言逻辑分裂在两处;
4. **零每页开销**:derive 规格随 codec 编译进 Plan 并按内容哈希缓存(`plan.py:193-236`),运行时是预编译闭包调用;
5. **LLM 面最小**:LLM 只写 codec.html 标注(`holes` meta 的 `derive` 键,`codec.py:166` 白名单已含),不触碰 python 执行面。

### 5.4 可选增强(方案 E):归纳期关系扫描提示

现状:derive 只来自作者(LLM)标注,归纳不自动提议(`induce.py` 无 derive 产出)。增强:归纳期跨样本做确定性预检——恒等字段对(所有样本上值相同的洞对)、现词汇可命中的组合关系(如 `slugify(title)==slug`、`url_join(base,path)==href`)——命中者写入 region digest 的 `relation_candidates`,由 LLM 决定是否标注为 derive / record_asserts。纯 authoring-time 证据生成,引擎零改动,与方案 A 的 volatile 证据化同构:**确定性代码产证据,LLM 做决定**。

---

## 6. 实施顺序建议

| 序 | 项 | 理由 |
|---|---|---|
| 1 | 方案 B 证据全量化 | 改动最小;修复回路输入质量是所有自治闭环的上限;U4 直接兑现 |
| 2 | 方案 D 区域 oneof | 自包含引擎特性(model/codec/extract/render/plan 各一小块),U6 的主体 |
| 3 | 方案 C router 候选列表 + unrouted 激活 | 依赖 B(全量证据)与 D 落地经验;U6 页级 |
| 4 | 方案 A volatile 证据化 | 随手改(tool.py 局部);U1 兑现 |
| 5 | 方案 E 关系扫描提示 | 可选增强;U7 的 LLM 发掘助推 |

与既有 batch-1(属性全量比对断言升级 + 路径级漂移定位)并行不冲突;规范形 Phase A 排在其后。

## 7. 与既有决策的衔接

- **零容忍(U3)= v4 D4 的再确认与外延**:D4 废除置信度闸门、首锚缺失即 drift;本文补充"永不引入比率/阈值/打分"为长期约束,quality 类数据只能作证据。
- **只增不改(U5)= v4 D2/v4-③ 的再确认**:promote 拒绝覆盖 + 双射门 + supersedes 已落地;方案 C 的"新页形 = 新增编号 codec"复用同一机制。
- **LLM 介入面**:一切价值判断(volatile 与否、oneof 拆分、derive 关系、路由/模板改哪个)在起草/修复期由 LLM 以全量证据裁决;运行时全确定、fail-closed——与 2026-07-04 评估决议(拒绝运行时 LLM 仲裁)一致。
- **规范形/属性比对**:oneof 的 arm 匹配同样运行在规范形锚点机制上,自动继承 batch-1 与 Phase A/B/C 的比对升级,无需专门适配。
