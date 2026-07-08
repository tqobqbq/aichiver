# G3 多形态匹配、派生关系与零漂移治理 —— 讨论决议与修改方案

状态:设计决议记录 v2(2026-07-05/06 讨论,07-06 外部审阅修正 + U10/U11 定稿;2026-07-08 代码与文档一致性修正)。
**实施状态(2026-07-08):方案 B / D′ / F 全部落地**——B = `drift_evidence`(全量 drift + >200 条 sidecar `reviews/failure-*.json` + `drift_ref`)+ evidence `capture` 引用 + `_compact_mapping` 白名单直通;D′ = `{{#oneof}}/{{#form}}` 全链(model `arms` / codec `_emit`+`_build` / extract 独立 sub_drift 试探 + 根部 `no_form_anchor` 泛化 + drift kind `oneof` / render 按 `record[field]["form"]` 选 arm / plan 逐 arm 子编译 / `merge_page_codecs` 工具);F = induce 去提议化(slug-derive、恒等断言、volatile 旗标全部撤除)+ 只读工具 `profile_codec_holes`/`scan_codec_relations` + 提示词词汇自动生成(`derive.vocabulary()`)。测试:`test_template_tree_oneof.py` 全链 + induce/wrapper/tool 改写,1324 绿。
关系:**补充** `g3-codec-html-template-design.md` v4(深化其 D3 volatile、D4 严格度、D6 跨值关系,并新增"多形态匹配"特性);不取代任何既有规格。
相关:属性全量比对与路径级漂移(batch-1,见 codec 评估决议)、规范形分阶段方案(2026-07-05 决议)与本文并行不冲突,衔接见 §7。

v2 变更(2026-07-06 审阅四条全部成立 + 两条新指令):
①**更正 §5.4 事实错误**——v1 称"归纳不自动提议 derive",实际 `induce.py` 今天就自动写 derive/恒等断言/volatile(见 §5.4);
②方案 C+D 合并为**统一 oneof(方案 D′)**:根部=页级、内部=区域级,同一机制(U10),方案 C(router 候选列表)废弃;
③方案 A+E 并入**方案 F(归纳去提议化)**:提议不在代码里做,LLM 用只读工具 + 词汇提示自行决定(U11);
④§3.1 补 U5 **范围限定**:FS 不可变仅覆盖编号工件,router/manifest 是可变指针层(审阅第 5 条);
⑤oneof 工作量从"最小推广"改判为**中等特性**(审阅第 2 条)。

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
| U10 | **(2026-07-06)同网址多页型与 DOM 区域多形态用同一机制、同一个 codec.html**:codec 内一个符号,内部若干形式**必须恰好出现一个**,顺序扫描;全不匹配才报漂移。根部(页级)与内部(区域级)没有差别。不同形式提取不同数据,交给 python 文件后能对应处理 |
| U11 | **(2026-07-06)induce/derive 的提议不在代码里做,由 LLM 决定**:可以在提示词里提示常见函数名,可以给 LLM 探索工具,但用什么工具、标什么注解由 LLM 决定,代码不做价值判断类提议 |

---

## 1. U1:volatile 两个特判是否必要

### 1.1 结论

**volatile 这个标记(语义)必要;两个特判(启发式)不必要作为引擎决策,降级为交给 LLM 的证据。**

跨页变化/不变只能做出二元裁决:恒定 → FIXED 字面量,变化 → 洞。而 volatile 是**第三种语义**,回答的不是"变不变"而是"变化的值有没有业务价值":标题、价格是变化且有价值(存储);CSRF token、nonce、时间戳是变化且无价值(不存,但形状要断言)。价值判断无法从方差推出,所以三态本身不可约减(即 v4 规格的 D3)。

但**判断哪个洞该标 volatile**是价值判断,按本项目哲学(LLM 只在起草/修复期介入、运行时全确定)应归 LLM。两个启发式目前只是归纳期的**提议器**,不是运行时法律——降级为提示对运行时零影响。

### 1.2 代码事实

volatile 的运行时语义(引擎法律,保留):

- 值**不写入 record**、渲染为空:`extract.py` 的 volatile 分支与 `render.py` 的 volatile/embedded 渲染分支共同保证;
- **形状断言**:`VolatilePlan` 对 number 断 range/digits、对 string 断长度/字符集,违反产出 `DriftItem(kind="volatile", "volatile_shape_mismatch")` → 进入 drift 集合 → 零容忍冻结;
- 从 JSON 载体投影目标中排除;
- 原始字节仍写入残差(`state.op(..., raw)`)——**存档不失真,断言容忍 ≠ 归档失真**。

两个启发式的现状:

- `safety.value_profile` 报告 `all_distinct`、`tokenish`、`alpha_and_digit`、`entropy_min`、`url_shaped`、`volatile_shaped` 等证据;
- `profile_codec_holes` 只对当前 codec `assert_extract` 成功的样本统计这些证据,并报告被跳过的不匹配样本数量与摘要;
- 归纳器不再把这些启发式写成 `Hole.volatile=True`;`{{@volatile:}}` 只能由 LLM/作者显式标注。

### 1.3 处置(v2:并入方案 F)

v1 方案 A(digest 附 volatile_evidence,旗标仍由代码写入)被 U11 收紧为:**归纳不再写 volatile 旗标**(归纳一律 `volatile=False`);启发式(`safety.value_profile`)的中间量(distinct 数、熵、字母数字混合、URL 形)经只读工具 `profile_codec_holes` 作为**证据**回报,`{{@volatile:}}` 由 LLM 亲手标注,`assert_codec` 自检。引擎侧 volatile 运行时语义(§1.2 前半:不存、渲染空、形状断言、残差保真)原样保留——那是运行时法律,不是提议。详见 §5.5 方案 F。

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

**范围限定(v2,采纳审阅第 5 条)**:文件系统级不可变仅覆盖**编号工件**——判定函数 `_is_numbered_crawler_artifact`(`package_promotion.py:79-85`)只认数字命名的 `N.py` 与 `N.codec.html`;`router.py` 每次 promote 无条件覆写;`manifest.json` 每次重写为合并清单(`:70-76`,旧 crawler 翻 `active:False`、新 crawler `active:True`,`:88-103`)。故 U5 的准确表述是"**codec 产物(编号工件)只增不改**";router/manifest 是**可变指针层**——"路由重指向"本身就要求它们可变——其审计不依赖 FS 不可变,而依赖 manifest 的 supersedes/active 血缘 + DB 包记录 + git 历史。若把 append-only 说成覆盖全包则过强。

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

## 4. U6/U10 功能一:多形态匹配 —— 现状:**已实现**;定稿方案 D′(统一 oneof)

### 4.1 落地核查

- **页级**:router 仍只按 URL 路由到一个编号脚本和一个同号 codec;页形分派发生在该 codec 根部 `oneof` 内,不引入 router 候选列表。
- **区域级**:`Hole.kind` 已包含 `"oneof"`,`Hole.arms` 保存声明序 `(form_name, Template)` 列表;根部 oneof 与内部 oneof 使用同一模型。
- **根部路由检查**:`assert_extract` 已将根锚检查泛化为 root oneof:任一 arm lead 存在即继续;全部 arm lead 缺失返回 `route_mismatch`/`no_form_anchor`。
- **试探隔离**:oneof arm 试探使用独立 `sub_drift` 缓冲;落选 arm 的漂移不会污染页面漂移,首个 clean arm 才 merge。

### 4.2 U10 裁定:合理,且优于 v1 的 C+D 双轨

v1 把页级(方案 C:router 返回候选列表)与区域级(方案 D:oneof 洞)拆成两个机制。U10 指令"根部与内部没有差别"更优,v2 采纳为定稿,理由:

1. **一个机制两处复用**:页级多形态 = 根部 oneof,区域多形态 = 内部 oneof;引擎只有一个分支,不再有 router 候选列表这条平行通道;
2. **消解审阅第 3 条的架构缺口**:方案 C 的未答问题——候选 2 命中后重执行谁的脚本?链接发现、脚本副作用、记账归属谁?——在单 codec 方案下**不存在**:一个 URL 模式 = 一个 `N.py` = 一个 `N.codec.html`,capture 一次、脚本一个,页形分派发生在 codec 内部,`N.py` 按 `record[field]["form"]` 分派后续处理;
3. **router 保持纯 URL 空间划分**:路由语义不被"按内容试探"污染;`unrouted` 保留字继续留给真正的 router 缺路由场景;
4. **确定性**:顺序扫描、首中即胜(声明序即优先级),无打分、无阈值,与 U3 零容忍一致;
5. **append-only 天然满足(U5)**:站点新增页形 = 起草新编号 codec(多一个 form)+ `supersedes` 旧编号,旧产物永久留盘。

**方案 C 就此废弃**(审阅第 3 条成立:它确有脚本重执行/归属/链接发现等未完成设计;U10 使其无必要)。

### 4.3 方案 D′:统一 oneof(定稿)

1. **语法**(根部与内部完全相同,一个符号):

   ```html
   {{#oneof page}}
     {{#form grid}}…整页或区域模板 A…{{/form}}
     {{#form list}}…整页或区域模板 B…{{/form}}
   {{/oneof}}
   ```

   `{{#form name}}` 只允许直接出现在 `{{#oneof}}` 内;config `holes` 记录该洞的 arm 名序列,arm 内字段照常登记(路径前缀 `page/grid/…`)。`codec.py` 的 `_emit`/`_build` 各加一对分支,与 `{{#each}}`/`{{#if}}`(`codec.py:57-60`)对称。
2. **模型**(`model.py`):`kind` 增值 `"oneof"`,`Hole` 增 `arms: list[tuple[str, Template]]`(与 `item`/`body` 并列)。
3. **提取**(`extract.py` 分派链加一分支):按声明序扫描 arm——先用该 arm 的 lead 锚预筛(缺失直接看下一个,代价一次 find);命中则 `child = state.fork()`,以**独立 sub_drift 缓冲**递归 `_extract(arm.parts, child, …)`;**胜出判据 = routed 且 sub_drift 为空且必填槽位齐**(该 arm 视角 status==ok);首胜 `state.merge(child)`、`record[p.field] = {"form": arm_name, **sub}`;落选 arm 的 sub_drift **丢弃**——试探≠断言:oneof 是显式声明的合法多形态,匹配其一即无漂移,与 U3 不冲突。
4. **全败**:`DriftItem(name, "oneof", "no_form_matched", observed=<各 arm 失败首因摘要>)`,`"oneof"` 加入 `extract.py:189` 的 drift kind 集合 → 零容忍冻结 → 全量证据交 LLM(方案 B)。
5. **根部特化(仅状态分类,机制不变)**:模板以 oneof 开头时 `_first_literal` 为 None,现有根锚检查失效——泛化为:**任一 arm 的 lead 锚存在**即通过;全部 arm 的 lead 都缺失 → `route_mismatch`(reason `no_form_anchor`,expected 列各 arm lead 前 48 字节)。这保留 U4 需要的"改路由还是改模板"分类信号:根部全锚缺失 = 页形完全陌生(LLM 考虑改路由或新增页形 codec);有 arm 锚命中但全部试探失败 → oneof drift = 页形认识但模板过期(改模板)。内部 oneof 全败恒为 drift。
6. **不同形态提取不同数据**(U6/U10 后半):record 以 `{"form": name, **arm字段}` 嵌套承载,根部与内部一致(不做根部拍平特例);`meta.record_schema`(自由 JSON,`codec.py` 白名单已含)可加 `oneof_forms` 描述各 arm 字段集;`N.py` 拿到 record 后按 `record["page"]["form"]` 分派——**一个脚本处理该 URL 模式的全部页形**,翻页/链接发现/记账归属清晰。
7. **渲染**(`render.py` 加对称分支):按 `record[field]["form"]` 选 arm 渲染其子模板,残差/掩码机制照旧——round-trip 字节还原逐 arm 成立,promote 前样本门无需特判。
8. **plan**(`plan.py`):预编译各 arm 子 plan + lead 锚;内容哈希缓存(`plan.py:193-236`)机制不变。
9. **多页形并入单 codec 的装配路径**:`induce()` 本就按页形返回多聚类;新增**确定性装配工具** `merge_page_codecs(codecs, form_names)`——把 N 份页形模板机械包装成一个根部 oneof codec。代码做机械装配,**是否合并、form 怎么命名由 LLM 决定**(与 U11 同哲学)。区域级 oneof 目前主要由 LLM 基于 `region_digest`、样本和 drift 证据手写;代码不自动发现/标注 `alignment_conflict`。
10. **工作量(诚实定级,采纳审阅第 2 条)**:**中等特性**——协同修改 model / codec(_emit+_build+转义+round-trip)/ extract(arm 扫描 + 独立 sub_drift + 根检查泛化 + drift kind 集合)/ render / plan(+ record_schema 约定与 promote round-trip 门适配)约 6 处及全链测试。v1 的"约 3 行""最小推广"只描述了 model 字段声明,作为整体判断是低估,v2 更正。
11. **性能**:典型页 = 落选 arm 各一次锚查找(bytes find)+ 胜出 arm 一次 fork(残差缓冲拷贝,无 DOM 重解析);最坏 O(k·n) 出现在全败(冻结路径,罕见);声明序扫描鼓励把最常见页形放第一个 arm。
12. **测试**:双 form(根部、内部各一组)两类样本均 ok 且掩码字节还原;第三形态页 → 内部 oneof drift / 根部全锚缺失 route_mismatch,证据含各 arm 失败首因;嵌套用例(oneof 内含 iter;iter item 内含 oneof);`{{#form}}` 转义与 `to_codec_html`↔`from_codec_html` 幂等;`merge_page_codecs` 装配后的 codec 对两类原样本 round-trip。`N.py` 按 `record["page"]["form"]` 分派是 authoring contract,尚无单独 generated-script e2e 样例。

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

### 5.4 v1 事实错误更正(审阅第 4 条成立)

**v1 此处曾断言"derive 只来自作者(LLM)标注,归纳不自动提议(induce.py 无 derive 产出)"——这是当时的事实错误**,已在 2026-07-06 对码核实:

- `_build_template` 收尾即调 `_propose_record_relations(tmpl)`(`induce.py:272`,def `:434`,docstring 自述"归纳只提议全样本成立的关系,LLM 仍可去除或扩展");
- `_propose_slug_derives`(`:467-494`):对全样本命中 `slugify(source)==target` 的洞对**直接写** `target.derive = spec`(`:488`)并登记 `template.meta["derives"]`(`:489,:493`);
- `_propose_equal_asserts`(`:497-517`):对逐样本恒等的洞对**直接写** `template.meta["record_asserts"]`(`:514,:517`)——这一处连审阅都没提到;
- 此外归纳还自动提议 volatile(`:429` `volatile=_is_volatile_values(vals)`,唯一旗标写入点)。

即:v1 审阅时的归纳**确实在代码里做价值判断类提议**(slug-derive、恒等断言、volatile 三类)。按 U11,这些自动提议已整体撤除并工具化——见 §5.5 方案 F。它取代 v1 的方案 A 与方案 E:不是"从零新增归纳期扫描",而是**把既有提议逻辑从归纳输出里剥离,搬到只读工具层**。

### 5.5 方案 F:归纳去提议化 + LLM 探索工具(U11 定稿,取代方案 A/E)

**裁定(U11 合理)**:与项目哲学同构——**确定性代码产证据和工具,LLM 做一切价值判断**(volatile 与否、derive 关系、恒等断言、oneof 拆分)。边界划法:归纳的**机械部分**(多页 token 对齐、fixed/hole/iter/opt/scope/embedded 结构发现)留在代码——那是跨页方差的确定性事实,LLM 无法对大页面做可靠的逐 token 对齐;归纳的**判断部分**(这个洞是不是噪声、这两个字段是不是恒等、这个字段能否由别的字段生成)全部移交 LLM。

1. **induce 去提议化**:`_propose_record_relations`、`_propose_slug_derives`、`_propose_equal_asserts` 与自动 volatile 旗标已从归纳输出路径移除(归纳一律 `volatile=False`,不写 `meta["derives"]` / `meta["record_asserts"]`)。归纳输出 = 纯结构。
2. **提议逻辑搬进只读工具**(逻辑不删、换层;写零字节,只回报证据):
   - `profile_codec_holes(codec_html, samples)` → 先过滤出对当前 codec `assert_extract` 为 ok 的样本,再按洞报告 distinct 数、样本值、熵/字母数字混合/URL 形、presence,并返回跳过样本计数/摘要 —— LLM 据此决定 `{{@volatile:}}` / opaque;
   - `scan_codec_relations(codec_html, samples)` → 同样只统计匹配样本;回报逐样本恒等对 + 当前工具显式枚举的一元 derive 候选与 `url_join(base,path)==target` 候选,每条带 `{fields, fn, verified_on: n}`。其他闭包词汇仍可由 LLM 直接标注并用 `assert_codec` 验证,不要求扫描工具穷举所有可能表达式。
   两者与 `induce_page_codec` / `assert_codec` / `render_codec_preview` 同层(`template_tree/tool.py` 纯函数,tool.py:1-8 的模块定位不变),按主线三方案暴露为 MCP 工具,**由 LLM 决定是否调用**。
3. **提示词**:derive 词汇名 + arity 从 `derive._VOCAB` / `_ARITY` 生成后注入(词汇扩展时提示自动跟进,永不过期),并声明"常见关系函数如下;可调用 scan/profile 工具探查;是否调用、是否标注由你决定"。
4. **闭环**:`induce_page_codec`(纯结构)→(可选)scan/profile →(可选)`merge_page_codecs`(§4.3-⑨)→ LLM 编辑 codec.html 注解 → `assert_codec` 自检 → 提交。**运行时引擎零改动**——derive/volatile 的提取/渲染/plan 语义仍是运行时法律(§5.1 全景不变)。
5. **测试**:归纳产物不含 volatile/derive/record_asserts;两工具在合成样本上回报预期候选(含"不该报"的负例:URL 形不报 volatile、巧合单样本相等不报恒等);不匹配当前 codec 的样本会被跳过并报告;端到端:LLM 注解后的 codec 过 `assert_codec` + round-trip;既有依赖自动提议行为的单测改写。

---

## 6. 实施顺序建议

| 序 | 项 | 理由 |
|---|---|---|
| 1 | 方案 B 证据全量化 | 改动最小;修复回路输入质量是所有自治闭环的上限;U4 直接兑现 |
| 2 | 方案 D′ 统一 oneof | U6/U10 主体;中等特性(model/codec/extract/render/plan + 全链测试),含 `merge_page_codecs` 装配工具 |
| 3 | 方案 F 归纳去提议化 + 探索工具 | U11;净删归纳提议 + 工具化搬迁,与 D′ 无耦合,可并行 |
| — | ~~方案 C router 候选列表~~ | **废弃**(被 U10 统一 oneof 取代,见 §4.2;审阅第 3 条的缺口即其死因) |
| — | ~~方案 A volatile 证据化~~ / ~~方案 E 关系扫描提示~~ | **并入方案 F**(§5.5) |

与既有 batch-1(属性全量比对断言升级 + 路径级漂移定位)并行不冲突;规范形 Phase A 排在其后。

## 7. 与既有决策的衔接

- **零容忍(U3)= v4 D4 的再确认与外延**:D4 废除置信度闸门、首锚缺失即 drift;本文补充"永不引入比率/阈值/打分"为长期约束,quality 类数据只能作证据。
- **只增不改(U5)= v4 D2/v4-③ 的再确认(范围见 §3.1 限定)**:promote 拒绝覆盖 + 双射门 + supersedes 已落地;方案 D′ 的"新页形 = 新增编号 codec(多一个 form)"复用同一机制。
- **LLM 介入面**:一切价值判断(volatile 与否、oneof 拆分、derive 关系、路由/模板改哪个)在起草/修复期由 LLM 以全量证据裁决;U11 把"提议权"也收归 LLM——代码只产结构、证据与工具,不写注解;运行时全确定、fail-closed——与 2026-07-04 评估决议(拒绝运行时 LLM 仲裁)一致。
- **规范形/属性比对**:oneof 的 arm 匹配同样运行在规范形锚点机制上,自动继承 batch-1 与 Phase A/B/C 的比对升级,无需专门适配。
