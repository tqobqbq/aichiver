# G3 codec.html 单文件页型模板设计(template_tree 演进规格)

状态:设计规格 v4(2026-06-11,v3 经第二轮 5 路深审后修订)
取代:`docs/g3-html-codec-contract-design.md`(提案,本文吸收其 opaque/assert-depth、JSON-path assert、extract_incomplete、编译缓存等机制并落到现有引擎);`docs/g3-template-wrapper-render-extraction-design.md` 的序列化格式部分(.hbs+sidecar 双文件方案废弃)
归纳算法沿革:token-diff 归纳算法源自已删除的 induction-spec / wrapper 两代设计文档,现行算法以本文 §6 与 `template_tree/induce.py` 为准
实现载体:**就地演进 `src/webarchiver/site_ai/template_tree/`,不新建 `html_codec/` 模块**

> **2026-07 取代注**:本文 §3.5"启发式只提议 volatile 标注"与 §6-⑦"关系发现自动提议"已被 `docs/g3-multiform-derive-zero-drift-design.md` 计划 F(归纳去提议化)取代——归纳不再写任何 volatile/关系提议,volatile 与派生关系由 LLM 基于只读工具 `profile_codec_holes` / `scan_codec_relations` 自行决定;{{#oneof}}/{{#form}} 多形态语法亦于 2026-07-07 加入,规格见同文。其余章节仍为现行权威规格。

> v4 修订(第二轮深审,3 blocker + 7 should-fix):①**深度索引原语**——R8 的"零结构单遍"对 opaque-skip / assert-depth=structure|self / scope 唯一性 / 嵌套迭代器是不可实现的(都是树概念),改用每页一次 O(n) 的深度/偏移索引(非 DOM、非逐记录重解析,§5.0),R8 诚实表述为"分词+深度索引一遍 + 锚点切分一遍"(§5.2);②**残差代数**——残差跨度必须不相交、由最粗区域独占;JSON 载体=单一残差区域、其洞 record-only(只提取不渲染)、载体内 volatile 仅断言无独立 delta(§4.2/§4.3);③**promote 强制不可变**——现行 promote 是 flat rglob 覆盖、无强制,改为拒绝覆盖已存在编号产物 + materialize 加双射门(N.py↔N.codec.html)+ manifest 记 supersedes 血缘(§1.4/§7.3);④补:跨字段相等断言原语(§3.3)、per-crawler 迁移(§9.1)、codec 保留/GC(§5.5)、规范形↔原文边界规则(§4.1)、删 §1.1 例子里的 url_patterns/page_required_selectors(§1.1)、若干 cite 订正。
> v3 决策(owner):①codec 与 N.py 绑定,命名 `N.codec.html`,**与 N.py 同为不可变追加式**;②`<pre>` 加入不折叠空白保护集(§4.1)。
> v2 修订要点(审查结论):①opaque 区域与 byte-exact round-trip 矛盾 → 声明放宽区掩码(§4.2/§7.3);②residual 同遍产出,不再二次 render+diff(§5.2);③JSON 载体走结构化匹配(§2/§4.3);④codec 路由补全(§1.4);⑤escaping、迭代器边界、derive schema、Kadoa 例外、既有包迁移补全;⑥订正代码事实。

---

## 0. 需求与决策记录

八条需求(R)与六条已拍板决策(D),本文一切设计回指这里。

| # | 内容 |
|---|---|
| R1 | 页面全量覆盖,包括 `<script>`/style/meta/属性;任何字节要么是被 assert 的字面量,要么是洞,**无静默丢失** |
| R2 | script 内 str/JSON 结构化处理:JSON 解析成树后,不变部分 assert、变化部分成带类型的洞;字符串用前后缀定界 |
| R3 | 不定个数标签:重复组一级构造,每页 N 不同(含 0)匹配同一模板 |
| R4 | 默认极强 assert:一切跨页不变量默认全 assert,放宽是显式例外 |
| R5 | LLM 可赋予模板局部能力:opaque 子树、assert 深度、重命名、派生、放宽 |
| R6 | 单文件产物,同时承载 assert+提取+渲染;产物即注释 HTML |
| R7 | assert 与提取同一遍完成 |
| R8 | 提取期性能最优先 |
| D1 | 模板引擎是**生产记录提取的唯一路径**;N.py 接收 record 后自由使用、自由决定是否/如何存表;路由、翻页、链接发现仍归 N.py |
| D2 | 产物 = 单个注释 HTML;每个 `N.py` 配一个同号 `N.codec.html`(包根,与 N.py 并列),**与 N.py 同为不可变追加式**;接受"HTML 形态源文件、非浏览器可执行"定位 |
| D3 | volatile 三态(assert 存在/形状,不 assert 值),且可由 LLM 最小化;模板表面必须易于 LLM 判断决策 |
| D4 | 严格度:第 1 个锚点缺失即记 drift;连续 K 个缺失升级 route_mismatch 并止损(K 是性能保险丝兼分类器,非检测阈值);废除 0.6 置信度闸门,2 样本也 assert |
| D5 | 匹配在规范形(空白规范化)上做,重建走 byte-exact + 每页残差补丁 |
| D6 | 跨值关系(相等/派生)放模板,用封闭函数词汇表(废除 eval);双重编码 JSON 支持解码链,封顶 2 层;LLM 减法适用于非噪音并同时放宽判断,以标注表达,禁止物理删除 |

补充采纳(源自 `g3-external-ai-crawler-research.md`,非 D 列表,列此以保 §0 为唯一权威来源):**Kadoa 历史数据验收门**(repair/regenerate 后用历史 capture 重提取 diff 才接受,§7.3);**调用层去浪费**(§5.3);**归纳期 O(ND) 对齐**(§6)。

理论根基(研究文档 §D):EXALG 占用向量定理——同类页面中跨页恒定者必为模板、变化者必为数据;本文的推广:**跨页恒定的"关系"必为约束**(两洞恒等、一洞恒可由另一洞派生)。提取原语 = Kushmerick 定界串(锚点切分);修复验收 = Kadoa"重生成确定性产物 + 历史数据 diff 通过才接受";LLM 介入形态 = workflow-use"agent 直接改写程序文件自身"。

---

## 1. 产物:codec.html

### 1.1 文件与构成

codec 与 N.py **一一绑定、同号命名**:`N.py` 的提取模板是包根下同号的 `N.codec.html`(如 `1.py`↔`1.codec.html`、`2.py`↔`2.codec.html`),与 N.py 并列在包根(不在 `contracts/`;`contracts/template.json` 退役,§9.1)。一个站点包随路由含多个 crawler,即多个 `N.py`+`N.codec.html`(§1.4)。

**不可变追加式 + promote 强制(v4 修订)**:`N.codec.html` 一经 promote 即不可改写;修复一个 crawler = 写**新的** `M.py` + 新的 `M.codec.html` + 新 `router.py` 重指向 M,旧版 `N.py`/`N.codec.html` 永久留盘。**注意:现行 `promote_site_package_files`(`site_packages.py:206-209`)是 flat rglob + `write_bytes` 无条件覆盖,不可变性仅是"agent 自觉选新号"的约定、零强制**——v4 把强制落到代码:promote 遇到已存在的编号产物(`N.py`/`N.codec.html`)若非逐字节相同则**拒绝覆盖**;materialize 加双射门(§7.3)。这条性质让 §5 的编译产物缓存几乎无需失效逻辑(§5.5)。

**一物三读**:

- **assert 读法**:文件里每个字面字节就是一条断言(规范形匹配,§4);
- **提取读法**:洞是捕获组,锚点切分一遍完成取值(§5);
- **渲染读法**:record 回填洞 + 残差补丁即逐字节重建页面(§4.2)。

```html
<!doctype html>
<html lang="en">
<head>
  <script type="application/webarchiver+codec">
  { "codec_version": 1,
    "contract_version": 1, "apex_hostname": "example.com",   /* 继承自 TemplateContractMeta,§1.3 */
    "page_type": "product_detail",
    "sample_count": 6,
    "record_schema": { "title": "text", "price": "number", "tags": "list" },
    "record_identity": ["url_slug"],
    "semantic_policy": { ... },           /* 原 TemplateContractMeta 字段,见 §1.3 */
    "record_asserts": [ { "assert": "equal", "fields": ["price", "price_json"], "tol": "numeric" } ],
    "failure_policy": { "default": "hard_fail" },
    "derives": { "url_slug": { "fn": ["slugify", {"field":"title"}], "match": "exact", "on_fail": "fallback_store" } },
    "volatiles": { "csrf": { "type": "string", "charset": "token", "min_len": 16 },
                   "build_id": { "type": "string", "charset": "hex" } },
    "defaults": { ... },                  /* {{@default:name}} 解析表,见 §3.4 */
    "schema_migration": null }            /* repair 时声明 rename/remove/add,见 §7.3 */
  </script>
  <title>{{title}} | Example Store</title>
  <meta property="og:title" content="{{title}}">
</head>
<body>
  <nav class="main-nav">...(跨页不变字节原样保留=断言)...</nav>
  <div class="ad-slot" data-wa--assert-depth="self">{{@opaque}}</div>
  <main>
    <h1>{{title}}</h1>
    <a href="/products/{{url_slug}}/reviews">Reviews</a>
    <ul class="tags" data-wa--min-count="0">
      {{#each tags}}<li class="tag">{{tag}}</li>{{/each}}
    </ul>
    <input type="hidden" name="csrf" value="{{@volatile:csrf}}">
    <script id="__NEXT_DATA__" type="application/json" data-wa--json>
      {"props":{"pageProps":{"product":{"id":{{product_id}},"title":"{{title}}","price":{{price}}}}},"buildId":"{{@volatile:build_id}}"}
    </script>
  </main>
  <footer>(c) 2026 Example Store</footer>
</body>
</html>
```

要点:

- **主体就是页面骨架**。跨页不变内容(导航、页脚、常量 script、SVG、注释、doctype)原样躺在文件里——既是渲染骨架也是断言集。对 LLM 而言 90% 是它读得懂的站点 HTML,这是相对 JSON 模板的本质可审查性优势(D3)。
- **HTML 形态源文件**:需要本包的 token-aware 解析器(基于 `lex.py`),不交给浏览器/DOM 序列化器;提供一键 strip 预览视图(§7.2)。

### 1.2 词法与转义(审查修订)

控制属性命名空间从 `data-wa-*` 改为 **`data-wa--*`(双连字符)**:HTML 属性名不能含反斜杠,v1 的 `\data-wa-*` 转义不可解析、破坏 round-trip。`data-wa--` 前缀保留给 WebArchiver;站点自有的 `data-wa-foo` 属性原样保留、无需转义(只有恰好以 `data-wa--` 双连字符开头的站点属性才需在 codec 配置 `owned_attr_prefixes` 里声明,极罕见)。

洞定界与转义,**单一 tokenizer 级转义扫描**,作用域明确:

- 洞:原子洞 `{{field}}`、原文区块洞 `{{{field}}}`、块 `{{#each}}/{{#if}}`、保留字 `{{@opaque}}/{{@volatile:name}}/{{@default:name}}`。
- 站点内容含 `{{` 时写 `\{{`(还原为 `{{`)。**转义扫描只发生在字面 HTML 与 JSON 载体文本中;不进入 rawtext 体(script/style/textarea/title/pre)与 `{{{原文区块}}}`**——这些原样存储,内部的 `{{`、反斜杠、正则一律不被解释(修 v1 "JS 里的 `{{` 被误解析"问题)。rawtext 内若确需放洞,只能整体作为 `{{{rich}}}` 或经 `data-wa--json` 走结构化路径(§2),不做体内文本插值。
- 属性值内允许字面量与洞混合:`href="/p/{{slug}}"`、`class="star {{rating}}"`——洞两侧字面前后缀即 R2 的 str 定界串。

### 1.3 与契约(TemplateContractMeta)的关系(审查订正)

codec 配置块**扩展**现行 `TemplateContractMeta`(`contracts.py:242-255`,`extra="forbid"` 在 :247):保留 contract_version/apex_hostname/record_schema/record_identity/semantic_policy/record_asserts/failure_policy,**新增** `derives`、`volatiles`、`defaults`、`schema_migration`。其中 `page_required_selectors` **不再入配置块**——由"边界节点字面量即断言"取代(§8)。`TemplateContractMeta` 当前 `extra="forbid"`,直接 `model_validate` 会拒绝新键——Phase 2 须放开/新增这些字段。契约继续"溶解在模板里",不另设文件。每个 N.codec.html 各带自己的配置块;包级治理如何从 N 份配置取 `change_plan`/`semantic_policy`,见 §9.1。

### 1.4 codec 路由与选择(审查补全 + owner 决策)

复用现行 router→N.py 模型,**codec 跟随 N.py**(与 D1、与不可变追加纪律一致):

- `router.py` 仍把 URL 路由到某个 `N.py`(`application/script_execution.py:280-299`,`route_url` 在 :286);该 crawler 的提取模板就是同号 `N.codec.html`,引擎据此加载。**一个 N.py 对应一个 codec**;codec 选择 = 路由结果,不靠"拿所有 codec 试匹配"。
- `§3.2` 的 `route_mismatch` 严格指"被路由到的 `N.codec.html` 未通过本页",而非"没有 codec 匹配"。
- URL 路由不到任何 N.py(全新页型/无法分类)→ 现行 `UnknownRoute`(定义于 `runtime_assertions.py:18`,由 `assert_route_resolved` :41-44 抛出;`script_execution.py:287` 调用 + :290-295 二次守卫)→ 新状态 **`unrouted`**(§3.2),交治理"提议新 crawler/归纳",而非"修现有 codec"。**注意**:§8 整体退役 `runtime_assertions` 时,**须保留/迁移** `UnknownRoute` + `assert_route_resolved`(路由路径仍要它),不可删。
- 修复即换号:漂移确诊 → 新 `M.py`+`M.codec.html`、router 把相关 URL 重指向 M;旧 `N` 留盘。**血缘**:manifest 记 `crawlers:[{script_id, codec, supersedes}]`(§7.3),使 Kadoa 验收门(§7.3)能定位"上一版 codec"做 diff——否则 router 重指后,包只是一堆无序编号文件,基线不可发现(manifest 现仅 scalar `script_id` 于 `site_packages.py:134`、router.py 被覆盖)。

---

## 2. 洞的类型系统

| 语法 | kind | 语义 |
|---|---|---|
| `{{field}}` | var/atomic | 原子值;规范形定位,存**原文字节**切片(仅去首尾空白,去除量入残差,§4.2) |
| `{{{field}}}` | var/rich | 原文区块(HTML 片段、script 体);渲染逐字回填,不转义不 sanitize |
| `{{#each f}}…{{/each}}` | iter | 重复组;`data-wa--min-count`/`max-count`(默认 min=样本最小、max=`*`);item 子模板递归同构,**须有非空前导锚**(§4.4) |
| `{{#if f}}…{{/if}}` | opt | 可选区块;有值则按子模板匹配/渲染 |
| `{{@volatile:name}}` | volatile | **存在+位置+形状被 assert,值不 assert、默认不入 record**;形状在 `volatiles` 表声明;残差承载其原文字节(§3.5/§4.2) |
| `{{@opaque}}` | opaque | 子树边界(§3.4);内容不 assert 不提取;round-trip 在此区段被掩码(§4.2) |
| 派生洞 | derived | 不单独占位;`derives` 表声明,值=词汇表函数(其它字段),**不存储**,渲染重算,提取同遍校验(§3.3) |

**JSON 载体洞(R2)**:`data-wa--json` 标注的 script(或自动识别的四类载体:ld+json、`__NEXT_DATA__`、application/json、尾部 `= {...};` 赋值)走**结构化**处理(§4.3),不是文本锚点:

- 洞写在 JSON 文本里,占据**完整的 JSON token 位置**(整个值,或整个键);编译期把 `{{name}}` 替换为唯一 sentinel 字面后 `json.loads`,解析完成再映射回洞。**禁止洞跨越 JSON 结构括号**(`{{obj}}` 不能展开成 `{...}` 结构——对象/数组洞捕获其原文 span,渲染时整段回填)。
- **JSON 字符串叶子内的部分洞(前后缀定界)合法**:`"id":"prod-{{n}}"`——前后缀 `prod-`/`"` 成为叶内字面断言(R2 的 str 定界在 JSON 内同样适用)。
- 带类型:洞落在 number 位→number、string 位→text、array 位→list。
- **解码链**:字符串叶子值本身是 JSON(双重编码)或属性值为实体编码 JSON 时,声明 `decode: ["html-entity","json"]`(链长≤2);每层解码后对所得树递归同构归纳/断言/提取;归纳期自动探测提议(叶值形似 JSON 且跨页解析后结构稳定),LLM 确认;热路径仅对 `{`/`[`/`%7B`/`&` 起头的叶子尝试再解码(§5.4)。

---

## 3. assert 语义:默认全强,放宽是显式标注

### 3.1 默认(无任何标注)

- 文件中**每个字面量都是断言**:标签结构、属性名与值、字面文本、script 骨架、JSON 常量路径。匹配在规范形上(§4.1)。
- 提取遍历中任一锚点未命中 → **立即记一条 drift**(节点地址、缺失锚点摘要、所在区域);resync 从现行静默跳过(`extract.py:24-28`)改为**必然留痕**。
- **连续 K 个锚点缺失(中间无任何命中,K 默认 4)→ 升级 `route_mismatch`,放弃剩余扫描**,返回已收集诊断与半成品 record。判罚在第 1 个,止损在第 K 个;K 只决定"还扫不扫",不决定"是不是 drift"。
- 废除置信度闸门:删除 `assert_page` 的 `confidence >= 0.6` 短路(`assertions.py:42-43`,`LOW_CONFIDENCE=0.6`);2 样本归纳的模板照常全量 assert,置信度退化为元数据。
- 迭代器:`count < min_count` → drift(`too_few_items`);min 不再被缺页 0 填充稀释——仅当样本确实出现过 0 项才含 0,否则取实测最小。
- 嵌套洞全量参与漂移检查:遍历 `walk_holes()`(修现行只查顶层 `holes()`,`assertions.py:50`)。

### 3.2 结果状态与双信号

```
ok | drift | route_mismatch | extract_incomplete | unrouted | error
```

- `extract_incomplete`:结构断言全过,但必填字段值缺失/不满足 schema 或形状——"页面没变形,但我没拿到数据"。
- `unrouted`:URL 路由不到任何 N.py(§1.4),交治理"提议新 crawler/归纳",非修复。
- **两个独立失明信号**(Browse AI 教训):结构断言 + **未解释残差**(§4.2)。结构全过但未解释残差持续上涨 = 模板悄悄变差,触发修复评估。

### 3.3 跨值关系断言(D6,EXALG 推广)

两种**不同**形态,审查确认 D6 要求二者都支持:

**(a) 派生(compute-one-drop-one)**:一值由其它值算出,**不单独存储**,渲染重算。`derives` 表声明 `target = expr`,条目键为 `fn`(S-表达式)、`match`(容差)、`on_fail`(策略):
```
"url_slug": { "fn": ["slugify", {"field":"title"}], "match": "exact",      "on_fail": "fallback_store" }
"full":     { "fn": ["concat", {"field":"first"}, {"lit":" "}, {"field":"last"}], "match": "normalized" }
"p2":       { "fn": ["number_format", {"field":"price"}, {"lit":"%.2f"}], "match": "numeric" }
```
封闭词汇表:`eq, identity, lower, upper, strip, slugify, concat, substr, number, number_format, date_format, url_join, json_get`;`fn` 是 S-表达式,参为 `{"field":name}` 或 `{"lit":value}`,可组合;每函数 arity/参类型在实现表固定,materialize 校验(§7.3)。**禁止任意表达式——废除 `derive.py:25` 的 `eval(expr, {"__builtins__": {}}, dict(env))`**(空 builtins 挡不住 dunder 链逃逸,且不可审查);`resolve/validate/enforce`(`derive.py:14-62`)改写到词汇表求值器。`model.Hole` 用结构化 `derive_spec`(S-表达式)取代现行 `derived_from: tuple[str]` + `derive_fn: str`(二者表达不了带字面参/组合)。派生洞不存储:表里只留一份,渲染重算——去重 + 服务 round-trip。

**(b) 跨字段相等断言(store-both,审查新增)**:两个洞**都提取且都存**,断言其值每页相等(用户明确要求的"assert 两值相等",这**不是**派生——派生会丢一侧)。放 `record_asserts`:
```
{ "assert": "equal", "fields": ["price", "price_json"], "tol": "numeric" }
```
`tol` 复用 `exact|normalized|numeric±ε|regex`;失败按 `failure_policy`。词汇表里的 `eq` 仅用于 (a) 的派生形态(`x = eq(...)`),不承担 (b)。

提取同遍校验:(a)(b) 两侧值都已在手,O(1) 比较,零额外解析。**归纳期自动发现**:对样本逐页检验候选关系(两洞恒等 →(b);slugify/数字格式化可达 →(a)),全员成立则提议,LLM 确认。

分界线:"值与值之间每页都成立的关系"→ 模板;"拿到 record 之后做什么"(查重、阈值、入表)→ N.py。

### 3.4 减法阶梯(D3/D6:LLM 对任意内容做减法并放宽)

减法**只能以标注表达,禁止从文件物理删除内容**(物理删除破坏渲染读法与 round-trip;materialize round-trip 自检会拒绝覆盖不全的 codec,§7.3)。四档,内容无关——噪音只是使用理由之一:

| 档 | 标注 | 还 assert | 还提取 | 渲染/round-trip |
|---|---|---|---|---|
| 1 | `data-wa--extract="false"` | 全部照常 | 否 | 照常渲染;该区原文字节由残差承载(计入**声明放宽残差**,不进失明信号) |
| 2 | `data-wa--assert-depth="structure"` | 子树标签骨架(忽略文本/具体值) | 否 | 区段被 round-trip 掩码 |
| 3 | `data-wa--assert-depth="self"` + `{{@opaque}}` | 仅边界节点本身(标签+稳定属性) | 否 | 区段被 round-trip 掩码 |
| 4 | `data-wa--assert-depth="none"`(+`data-wa--optional`) | 无(存在与否都不问) | 否 | 区段被 round-trip 掩码 |

档 3 即广告位场景:`<div class="ad-slot" data-wa--assert-depth="self">{{@opaque}}</div>`——内部 y 标签出现几个、出不出现、内容如何,**永不计 drift**。诚实声明:**opaque + 不存 raw = 该区域逐页内容按声明不可重建**(掩码区不进残差,§4.2),这是 LLM 被授权的显式取舍。

**区段边界如何定(关键)**:档 2/3/4 要在单遍前向扫描中**跳过**一段任意内容的子树,必须知道它在活页上**何处结束**。仅靠"扫到下一个字面锚"会在 `<div class="ad-slot">…任意嵌套 div/iframe…</div>` 中途误命中。解法 = §5.0 的**深度索引**:从边界开标签(深度 d)出发,跳到深度首次回到 d 的 token(其配对闭合),在该字节偏移处恢复。这不需要 DOM 树、不需要逐记录重解析(§5.0)。`lex.py` 现有的 rawtext 首个 `</name>` 正则**不能**推广到此(它只对 script/style/textarea/title 不嵌套才成立)。

`{{@opaque}}`/档 2/档 4 的渲染展开策略:`{{@default:name}}`(从配置 `defaults` 表取——可为字面或一段存在 codec 文件内的样本快照,是"不存 per-capture raw"的唯一例外,作用域限 codec 文件自身)、空、或样本默认快照。预览渲染(§7.2)用之;**这些区段不参与 capture 期残差与 round-trip 等式**(§4.2 掩码)。

### 3.5 volatile 三态(D3,审查修订;**提议机制已被 multiform 计划 F 取代**,见文首取代注)

每页随机值(nonce/csrf/build id/时间戳)既非常量(不能 assert 值)也非数据(不值得存):标注 `{{@volatile:name}}`,**assert 存在 + 位置 + 形状**(`volatiles` 表:`type` = string|number,`charset`/`min_len`/`max_len` 或数值 range/digits)。值不 assert、默认不入 record。

**渲染基线统一(关键修订)**:capture 期与 re-render 期都用**同一确定性填充**——volatile 一律填**形状占位/空**。于是普通(HTML 文本/属性中的)volatile 原文字节由残差 delta 承载(§4.2),`render+residual==page` 成立。re-render(无 record 值)只是预览,本就不承诺 byte-exact。**JSON 载体内的 volatile**:仅断言其路径存在 + 类型/形状(string 位 charset/len,number 位 range/digits),**无独立残差 delta**——其字节已由整段载体残差区域承载(§4.3 独占规则),避免双重计数。

**废除静默删除**(`induce.py:318-319` + `safety.is_volatile`):启发式只**提议** volatile 标注;URL 形态属性值(href/src/action,以 `/`、`http` 起头)一律提议为数据洞而非 volatile(修审计实测"商品 href 被当 nonce 删");LLM 可改标。

---

## 4. 匹配与重建语义(D5)

### 4.1 匹配:规范形(惰性,审查修订)

- 每页**惰性**规范化:连续空白折叠为单空格,**不物化第二份页面字符串**;只产出并行原始数组 `runs`(`array('I')` 的 raw_offset 与 delta),供锚点定位用。不折叠空白的保护集 = **script/style/textarea/title/pre**(前四者见 `lex.py:20`,**`pre` 为本设计新增**,owner 决策);保护集内逐字保真,JSON 载体另走结构化读法(§4.3)。无空白差异的页(压缩部署)直接走恒等映射,跳过 runs。
- 模板编译期对锚点同样规范化。锚点匹配、断言、resync 全在规范形上 → 美化/压缩部署、tab/space、缩进抖动、属性间空白对断言零影响;审计的"迭代器分隔符烤进 item 尾字面量污染最后一项"一并消失。
- **规范形↔原文边界规则(审查补全)**:折叠空白 run 对偏移映射是**原子**的——一个规范位置只映射到原文 run 的**边界**,绝不落在 run 中间;原子洞的边缘空白一律归该**洞的残差**(不归相邻锚点)。这样"规范形匹配"与"原文字节切值"对洞边界的判断一致,不会多切/少切一段空白(配 round-trip 测试:多字节空白 run 跨洞边界)。
- 属性顺序与引号风格:**不规范化**(保持字节断言,变更即 drift);若实际站点无害重排,以 LLM 对该节点降档 `assert-depth="structure"` 应对,不全局放宽。

### 4.2 重建:byte-exact(声明放宽区掩码)+ 残差(审查修订)

- **值取原文字节**:洞值经 `runs` 二分(O(log runs))切回原文区间;原子洞仅去首尾空白(去除量入残差)。值是原文字节,**内部空白抖动如实进 record**(只有边缘被 trim)。
- **残差代数:跨度不相交、最粗区域独占(审查 blocker 修订)**。残差是一条左到右、**互不重叠**且有序的 `(raw_offset, replaced_len, original_bytes)` 列表,一次 splice 应用(O(n+residual))。同一遍里有多个 delta 生产者(边缘 trim、空白抖动、volatile 值、档1 `extract=false` 区段、整段 JSON 载体区域);**任何被更粗区域(JSON 载体 / opaque 带快照 / extract=false)覆盖的字节,由该粗区域独占**,更细的生产者(volatile、边缘 trim)**不得**在其内部再发 delta。materialize 断言残差不相交且有序(§7.3),否则两条重叠 splice → 重建损坏。
- **残差在提取同遍内顺带产出,不做二次 render+diff**(§5.2):单遍前向扫描时,凡遇到"规范形匹配但原文≠规范"的空白 run、被 strip 的边缘、volatile/档1/载体区段,按上面的独占规则记一条 delta。
- **round-trip 不变式(修正为条件式)**:`apply_residual(render(template, record)) == page` 成立,**但在声明放宽区段(opaque / assert-depth structure|none / `{{@opaque}}`)被掩码**——这些区段的逐页原文不进残差、不参与等式。等价表述:**byte-exact 仅在"声明放宽区之外"逐字节成立**。
- **残差分两类,只有一类是失明信号**:
  - **声明放宽残差**:档 1(extract=false)区段原文 + 掩码区(若选择存样本快照)——这是 LLM 有意为之,不进失明信号。
  - **未解释残差**:洞边缘 trim、空白抖动、volatile 值、实体形式差异——其均值/趋势进 quality;持续上涨触发修复评估(§3.2 第二信号)。
- 渲染语义(已翻转):重建渲染**逐字回填、不 escape/不 sanitize**(值来自页面原文,本就是合法转义形态;byte-exact 由残差兜底);安全过滤属于对外服务层/预览层,不属于 `template_tree.render`。生产 codec 路径已按该模型运行,`render.py` 不再承担 HTML sanitizer 职责。
- 同模板页 raw 去重(record+残差替代 raw)是 `storage_lifecycle` 后续选项;本设计只负责把等式做成立。

### 4.3 JSON 载体:结构化匹配(审查补全)

JSON 载体**不走文本锚点**,避免键序/浮点格式/空白把 byte-exact 打死:

- **解析一次**(`json.loads`,或大载体走流式,§5.4):跨页**常量叶路径**=断言(**键序不敏感**:重排键的页仍 `ok`),**变化叶路径**=带类型洞。这接回现为死代码的 `embedded.align()`(`embedded.py:73-84`,其 `json.dumps(sort_keys=True)` 比较即键序无关)。
- **值捕获原文 token**:number 洞存原始文本 token(`1.0` vs `1`、`1e3` 保真,不经 float 往返);string 洞存原文。
- **重建:载体 = 单一残差区域,洞 record-only(审查 blocker 修订)**。整个载体的原文 span 作为**一个**残差区域整体承载、整段回填,byte-exact 由它恢复(不靠重新序列化树)。因此载体内的洞是 **record-only——只提取进 record,渲染时不回填**(它们的字节已在载体残差里);载体内的 volatile 同理**仅断言形状/存在,无独立 delta**(§3.5)。这消除了"载体既算残差区域、又按洞逐个发 delta"的双重计数(残差代数 §4.2 的独占规则)。
- **常量路径漂移不被残差吞掉(审查修订)**:载体残差**不是**无脑逐字节快照——常量叶路径必须在 parse 期结构化比对,变更走 drift(`json_path_*` 诊断,带 `$.props.pageProps...` 路径);只有**声明不敏感**的字节差异(空白/键序/等价数值格式)才允许进载体残差。否则改了常量却字节级 round-trip 通过 → §3.2 第二信号在载体内失明。

### 4.4 迭代器项边界(审查补全)

- item 子模板**必须有非空前导锚**(item 起始的开标签字面,如 `<li class="tag">`);若 item 以洞起始(`{{x}}<span>`),归纳期须 hoist 容器子开标签作隐式 item 边界锚,无法 hoist 则 materialize 报 `iterator_unanchored` 失败(§7.3),不带病上线(现行 `extract.py:53-66 _items`:空 lead 会退化为仅 `pos` 步进、靠 `:62-63` 的 `newpos<=start: break` 防空转——脆,以强制前导锚根治)。
- 项末边界 = 下一项前导锚 OR 块末(末项无尾分隔符,在规范形上自然成立)。
- **嵌套迭代器**:外层切块时**先**算每个外层 item 的 `[start, 下一外层前导锚)` 区间,内层严格在该区间内消费(把 `end` 下传给每次 `find` 与 `_next_anchor`,§5.0/§5.1);修审计"内层个数不定时外层碎裂成垃圾洞"。无需树,只需字节区间纪律。

---

## 5. 执行模型:源格式 ≠ 热路径格式(R7/R8)

### 5.0 深度/偏移索引原语(审查 blocker:让结构断言与零-DOM 共存)

R4/R5 的结构断言(assert-depth=structure/self、opaque 跳过)与 §5.1 的"作用域唯一性 / 父 span 内 resync"都是**树概念**,在纯 flat `str.find` 机器上不可实现。但**不需要 DOM 对象树、不需要逐记录重解析**——只需在分词时**顺带建一份每页 O(n) 的整数侧表**(深度/偏移索引):

- 每 token 记 `(depth, byte_offset, matching_close_offset)`;`depth` 由开标签 +1 / 闭标签 −1 / void 0 累计。一遍前向即可,产出三个并行整数数组,无对象图。
- **opaque/structure/self 跳过**:从边界开标签(深度 d)用 `matching_close_offset` 直接跳到配对闭合的字节偏移,在那里恢复扫描——正确处理任意嵌套(`lex.py` 的 rawtext 首闭正则做不到,§3.4)。
- **assert-depth=structure(档 2)的"子树标签骨架"** = 该子树内 `depth == root_depth+1` 的开/闭标签 key 的有序子序列;逐项比对,忽略文本与具体值。
- **"作用域 / 父 span"具体化为字节区间** `[start, end)`:把 `end` 作为 `str.find(sub, start, end)` 的第三参下传——前缀唯一性复核、resync 前看、嵌套迭代器消费全部限定在区间内,不会扫到页尾(§5.1 / §4.4)。

这份侧表是 §5.2 热路径的前置一遍;它与锚点切分遍合起来是**两遍 O(n)**,仍无 DOM、无逐记录重解析。

### 5.1 编译(每 codec 一次)

`compile(codec) -> Plan`,按 **codec 内容哈希**键控 LRU(不掺 path/mtime,§5.5):

- **锚点计划**:每字面量取**有界判别前缀**(默认 ≤64 规范字节);**编译期为每个前导锚预算"在其作用域内是否唯一"**——唯一者直接用前缀定位;非唯一者(如每个 `<li class="tag">`)武装"全字面量复核"(在 `[pos, 父 span end)` 区间内取首个命中再核全字面,区间由 §5.0 深度索引给出),只有这类才付复核成本。每洞 resync 锚点表预算;迭代器 item 内 `_next_anchor` 以下一项前导锚为界、resync 最多前看 ⌈K⌉ 个字面、每次 `find` 限在 §5.0 给出的当前父 span `end`(消审计 O(items×block) 二次方,防 miss 簇扫全页尾)。
- **JSON 计划**:每载体编译路径访问器(热路径禁解释 JSONPath 字符串)、**投影表**(只物化数据路径与待 assert 常量路径,废全叶平铺)、sentinel 映射、解码链。
- **派生计划**:S-表达式解析为可调用,容差/策略绑定;regex 模式预编译。
- **渲染计划**:字面段数组 + 值查找序列 + 掩码区标记。
- **volatile 形状匹配器**(预编译 regex)、规范化器参数。

### 5.2 每页热路径(深度索引一遍 + 锚点切分一遍)

```
depth_index(page)                            # §5.0:一遍 O(n),三个整数数组,无 DOM 对象树
match + assert_extract(plan, page, idx) ->   # 第二遍前向锚点切分:
    (status, record, drift[], residual[], quality)
    #   规范形定位锚点(惰性 runs)、断言、提取、迭代器切分、
    #   opaque/structure 借 idx 跳子树、JSON 载体各 parse 一次 + 投影、
    #   派生/相等校验、volatile 形状、顺带累计 residual span —— 同一遍
```

承诺(**审查诚实表述**):**无 DOM 对象树、无逐记录重解析;热路径 = 一遍分词+深度索引(§5.0)+ 一遍锚点切分**(两遍 O(n),非"零结构单遍");每 JSON 载体恰好一次 parse;锚点缺失即记 drift,连续 K 个止损;**无第二次 render+diff**(残差同遍出)。二次 render+diff 仅用于 materialize 自检(§7.3),不在生产 capture 路径。

### 5.3 必须一并消灭的调用层浪费(审计实测)

- 旧 `script_execution` template.json 路径每 URL 重读+pydantic 重验 → §5.1 Plan 缓存(按内容哈希)命中;
- 每条 record 重新 selectolax parse_html(调用在 `script_execution.py:334`,循环体 :337-339;parse 在 `runtime_assertions.py:116`)→ 整体被引擎单遍取代(§8);
- `script_runtime/loader.py:21-32`(exec 在 :31)每次渲染 importlib 重 exec 脚本模块、`package_runtime.py:36-40` 重派发 router → 按 (path, mtime) 缓存模块(N.py 模块用 mtime 可;**codec/Plan 必须内容哈希,§5.5**);
- `scripts/system/site_script_base.py:174`(`_render_rows:156` 调用)每次渲染重读 JSON → 同 Plan 缓存(注意:这是 `scripts/system/` 运行时基类资产,不在 `template_tree/` 内,改造须触达该资产);
- 旧工具面 `assert_page_against_template` 每次重拉 10 样本重归纳 → 已改为吃产物的 `assert_codec`/`assert_extract`(§7.2)。

### 5.4 大 JSON 载体(审查补强,R8)

**投影不省 `json.loads`**:`loads` 仍解析整块。对多 MB `__NEXT_DATA__`,parse 本身就是主成本。大载体(超阈值)改用**流式/区间扫描**(`ijson` 或手写 span scanner),只取编译投影路径与待 assert 常量路径,**绝不构建完整对象树**;解码链同理,仅对疑似前缀的叶子下钻。

### 5.5 Plan 缓存键与失效(审查补全)

- **不可变追加纪律 → 失效问题消失**(v3):`N.codec.html` promote 后永不就地改写;一次修复是**新号** `M.codec.html`,router 重指 M。于是产物内容与文件号都不变,缓存条目天然稳定,**不存在"温 worker 供旧 Plan"的失效问题**(v2 此处的隐忧由 owner 的追加式决策直接消除)。
- Plan 按 **codec 内容哈希**键控:同内容 codec(跨包、跨历史版本)共享一条编译产物;草稿迭代期每次编辑产生新哈希,旧 Plan 自然老化淘汰。生产侧因不可变,(package, N) 与内容哈希一一对应,按 N 读 codec 即得稳定 Plan。
- LRU **显式容量**:按工作集(并发包数 × 每包活跃 crawler 数)配置、可调;键纯内容哈希。**禁止用 mtime 做键**(冗余且脆),不可变性已保证正确。
- **磁盘保留/GC(审查补全,与内存 LRU 不同)**:追加式让每次修复留下一份**整页大小**的 `N.codec.html` + `N.py`,在 10⁹-URL 多站点规模下是无界单调增长。须有保留策略:每 crawler 保留最近 K 个版本(或仍被保留 capture 引用的版本),其余由维护任务回收;或对**被取代**的旧 codec 做内容寻址 + 压缩(§5.5 已按内容哈希,扩到产物 CAS 即可跨版本共享)。Kadoa 验收只需"上一版"(§7.3),故 K 可小。至少明确增长上界与回收者。

---

## 6. 归纳改造(冷路径,但决定能否对真实站点建模)

保留:字节保真分词(`lex.py`)、迭代器预扫、N-way 合并总体结构、页型聚类。修订:

1. **对齐换 O(ND)**:`induce._lcs` 全矩阵 DP(O(m·k) 时间与**内存**)在真实页(10⁴–10⁵ token)不可行,换 Myers / histogram diff(仅冷路径);
2. **属性并集**:`_emit_tag`(`induce.py:307-329`)对**所有**样本页属性求并集(修"只看第一页属性"静默丢失);引号风格保留原文(修单引号内含双引号的损坏输出);
3. **注释/doctype/PI 成洞**:变化的注释等与 text/rawtext 同等成洞,不再冻结第一页字节;
4. **迭代器判定加跨页证据**:单页连续 ≥3(现行)之外,增"单页连续 ≥2 且跨页计数不一致"路径(修"每页 1~2 项列表退化成 opt 洞、提取返回 None"的静默丢数据);LLM 可用 `data-wa--min-count` 手工指定;item 前导锚 hoist(§4.4);
5. **volatile 只提议不删除**(§3.5);
6. **JSON 不变/可变切分接回管线**:`embedded.align()`(现死代码,仅 `test_template_tree_wrapper.py:68` 调)在归纳期对载体 JSON 跑结构化切分,产"常量路径=断言、变化路径=带类型洞"(§4.3),自动探测解码链。**注意 `embedded.match`(`induce.py:295`)/`parse_named`/`flatten`(`extract.py:43-45`)是活代码,迁移中须继续工作**;
7. **关系发现**(§3.3):~~洞间恒等/可派生关系自动提议~~(已被计划 F 取代:改为只读工具 `scan_codec_relations`,LLM 决定);
8. **whitespace 恒常性判定与 §4.1 对齐**:跨页文本比较在规范形上做(现行 strip-比较但记第一页原文,改为记规范形 + 残差);
9. 归纳输出直接是 `codec.html`(`to_codec_html`),洞名带可读临时名待 LLM 改名/标注。

---

## 7. LLM 接口:agent 直接改写 codec.html(workflow-use 范式)

已落在 mainline-3 CLI-agent 工具面之上:agent 通过 read-only 证据工具(`query_table`/`fetch_artifact_content` 等)取样,再在授权草稿目录直接写 `N.py` + 同号 `N.codec.html` + `router.py`。

### 7.1 生成流

1. agent 经 `query_table`/`fetch_artifact_content` 走证据,调 `induce_page_codec` 得初稿 codec.html + 区域摘要;
2. agent 在草稿区**直接编辑 codec.html**:改名、标 volatile、降档 assert-depth、声明 derives/decode、调 min-count——所有"赋能/减法/放宽"都是对这一个文件的可 diff 编辑;
3. 每轮编辑后调 `assert_codec` 自检(底层执行 `assert_extract`,§7.2),直到样本页全 ok;
4. 返回 ControlEnvelope,artifacts 含 `N.codec.html`(与同号 `N.py` 配对)+ N.py + router.py;materialize 编译校验(§7.3)。

### 7.2 工具面(MCP,read-only + 草稿自检)

- `induce_page_codec(apex, page_type?, limit)` → `{codec_html, region_digest, samples_used}`。**region_digest 是 D3"易于判断"的核心**:每区域/洞一行——**稳定节点地址**、角色猜测、kind、presence/count 包络、2~3 真实样本值、当前 assert-depth、(若 JSON)路径树摘要。
  - **稳定地址 grammar**:结构路径 `(tag, 结构类元组, 同键兄弟序数)` 段(复用 `lex.py` structural_classes 作身份,hash 类不破稳定性),JSON 载体节点附 json-path 后缀;迭代器**寻址容器而非项**(N 变化不破地址)。地址由 induce 重算;首次编辑后,**文件内位置**(LLM 在被寻址节点插 `data-wa--*`)成为后续 durable 锚。
- `assert_codec(codec, capture_id)` —— **吃产物**(草稿内容),对指定 capture 跑完整 §5 流程,返回 `{status, record, drift, residual_breakdown, quality}`。这是 agent 的"编辑→自检→收敛"闭环,不再从样本重归纳。
- `render_codec_preview(codec, record?)` → strip 视图 / 回填样本值的可读 HTML(人与 LLM 复核)。
- 旧工具别名 `induce_page_template`/`assert_page_against_template` 已移除;工具注册面只暴露 codec-era 名称。

### 7.3 materialize / promote 治理门

- 解析与 schema 校验:codec 词法合法、配置块过扩展后的 `TemplateContractMeta` schema、derive 词汇表 arity/类型且 target 必须绑定真实派生洞、`record_asserts` 相等断言字段闭合、`record_identity` 字段闭合、volatile 形状(含 JSON `volatile_paths`)、解码链长合法、**真实 record 字段与 record_schema 闭合**(普通洞 + JSON `data_paths/path_fields/string_parts` 投影字段;完整 authored schema 字段无效则大声失败,不静默替换)、迭代器有前导锚(§4.4);
- **不可变追加门(审查 blocker 修订)**:① **双射**——枚举包内编号脚本与 codec,断言 `N.py ↔ N.codec.html` 一一对应(无孤儿、无错号),否则 fail-closed(旧 materialize 仅按文件名拷脚本、写单一 template.json,从不校验配对);② **promote 拒覆盖**——promote 遇已存在编号产物非逐字节相同即拒(§1.1);③ **血缘**——materialize 写 manifest `crawlers:[{script_id, codec, supersedes}]`,供 Kadoa 门定位上一版。
- **样本 round-trip 自检(掩码版)**:对归纳样本逐页 `assert_extract` 全 ok 且 `apply_residual(render)==page` **在声明放宽区之外**成立(opaque/structure/none 区段掩码后比较,§4.2);并断言**残差跨度不相交且有序**(§4.2 残差代数)——物理删除内容、覆盖不全、错误转义、残差重叠在此被拒,**失败死在 materialize,不死在生产**;
- **Kadoa 验收门(repair/regenerate 路径)**:新 codec 对该页型最近 M 个历史 capture 重提取,与既存 record diff;字段覆盖率不降、身份键稳定、未解释残差不升才允许 promote。
  - **有意 schema 变更的逃生门**:codec 配置 `schema_migration`(或 ControlEnvelope)声明 `{renamed:{price:amount}, removed:[x], added:[y]}`,验收门据此先变换历史 record 再 diff(renamed→按新名比、removed→豁免覆盖降、added→不罚);身份键变更须声明 key 迁移。未声明的下降仍然失败(防误删)。

---

## 8. 生产接线(D1)

- `script_execution` 对每个 capture:路由得 N.py 及其 codec(§1.4)→ Plan 缓存命中 → `assert_extract` 一遍 → `(status, record, drift, residual, quality)`;
- **record 交给 N.py**:`extract_records(page) -> list[record]` 的实现体即引擎调用;N.py 自由加工、**自由决定是否/如何存表**(店铺逻辑、查重、聚合、入哪张表都在这层);`discover_links`、翻页、路由不变,仍是 N.py/router.py 的事;
- `runtime_assertions.assert_html_structure` 与 `TemplateContract` 独立加载路径**整体退役**:per-hole 形状约束(原 `field_assert` 七键)收编为 codec 洞级 `data-wa--*`/配置,同一遍执行;`page_required_selectors` 由"边界节点字面量即断言"取代。**例外**:`UnknownRoute` + `assert_route_resolved`(`runtime_assertions.py:18,41-44`)服务的是**路由**而非结构断言,退役该模块时须保留/迁移它们(§1.4 的 `unrouted` 依赖)。
- drift/route_mismatch/extract_incomplete/unrouted 与未解释残差趋势进既有治理:冻结、修复评估、repair prompt 只吃 compact evidence(失败锚点区域、字段覆盖、残差曲线、2~3 失败 capture id);
- 修复 = agent 重写 codec.html(回 §7),过 §7.3 验收门才接受——AI 修复、确定性产物运行、历史数据把关,完整对应 Kadoa 闭环。

---

## 9. 实现分期(TDD,本地 `make test`,不建 GH Actions,不主动 commit)

每阶段须同步改写/删除被退役面的活测试(`test_template_tree_wrapper.py`、`test_template_tree_tool.py`、`test_template_tree_assertions.py`、`test_template_tree_render_wiring.py`、`test_site_ai_g3_governance.py`),"全绿"方可达成。

| Phase | 内容 | 退出条件 |
|---|---|---|
| 0 | 引擎纠错(与格式无关):属性并集、注释/doctype 成洞、volatile 只提议+URL 保护、引号保真、迭代器变长计数判定(<3)+前导锚守卫、嵌套洞全量断言、`_lcs`→O(ND)、**eval→derive 词汇表(结构化 derive_spec)** | 审计 R1×4 + R3 变长计数 + derive 安全 + Myers 等价 + 嵌套断言 各有回归;全树绿。**R3 美化格式/嵌套变长留 Phase 1(需规范形+字节区间);Phase 0 不退役任何面** |
| 1 | 严格断言:**规范↔原文偏移映射(canon.py)**、resync 留痕、首缺即 drift、连续 K 止损、`extract_incomplete`、废置信度闸门、惰性规范形匹配 + runs 偏移表 + 规范↔原文边界规则;assert/extract 合并为单遍 `assert_extract`(R7) | "篡改页脚→drift""换常量 script→drift""美化部署→ok""缺必填值→extract_incomplete""异类页→route_mismatch"测试 |
| 2 | codec.html 序列化:token-aware 解析/发射器、`to_codec_html`/`from_codec_html` 无损往返、`data-wa--` 转义、配置块(扩展 `TemplateContractMeta`,放开 extra)、§1.4 路由/选择 + **§5.0 深度/偏移索引(opaque/structure 跳子树的首个消费者)+ unrouted 状态**;**materialize 双射门 + promote 拒覆盖 + manifest `crawlers[]` 血缘** | codec ⇄ Template 往返字节等价(含 JS 内 `{{`、JSON 串内 `{{`、`data-wa-foo` 站点属性);嵌套 div 的 opaque 跳到外层闭合;双射/拒覆盖/血缘有测试 |
| 3 | 编译与缓存:Plan(锚点+唯一性 verify 触发/JSON 投影/派生/渲染计划)+ 内容哈希 LRU(显式容量);调用层浪费清除(§5.3);**残差同遍产出 + 残差代数(不相交独占)**+ residual_breakdown + quality | 热路径基准:深度索引一遍 + 锚点切分一遍,每载体 1 parse,Plan 零重建,capture 路径无 Myers;残差不相交断言 |
| 4 | JSON/str 深化:`embedded.align` 接回归纳、**JSON 结构化匹配**(键序无关、原文 token 保真、载体单一残差区域、洞 record-only、常量路径 parse 期 drift)、JSON 内部分洞、解码链(≤2,流式大载体)、关系发现 + 派生 + **跨字段相等断言**端到端 | `__NEXT_DATA__` 常量改→drift;键重排→ok;`1.0`vs`1`保真;双重编码提取;派生四策略;store-both 相等断言 |
| 5 | 生产接线(D1):引擎为唯一提取路径、`runtime_assertions` 结构断言退役(保留 UnknownRoute)、N.py 消费接口、治理信号接入;**per-crawler 迁移(§9.1)+ codec 磁盘保留/GC(§5.5)** | books.toscrape 全流程:capture→assert_extract→N.py 存表→render 回放;多 crawler 包迁移测试;保留策略测试 |
| 6 | LLM 闭环:`induce_page_codec` + region_digest(稳定地址)、吃产物的 `assert_extract`、preview、prompt 改写、减法阶梯端到端、Kadoa 验收门 + schema_migration;移除旧工具别名 | agent 在草稿区完成"归纳→编辑(含 opaque/volatile/derive)→自检→materialize"全程 |

Phase 0–6 已按当前主线整体推进;§13 记录当前工作树状态。后续不再按 MCP 工具面落地作为阻塞条件推进,而是按 R/D/治理门逐项审计剩余风险。

### 9.1 既有包迁移(共享 template.json → 同号 N.codec.html)

现有已 promote 包持单一**共享** `contracts/template.json`(旧 JSON 模板格式,promote 时被覆盖)、无 codec.html;迁移方向是**正向**,且要落到不可变追加模型:

- **一次性 backfill,per-crawler(审查修订)**:对每个 promoted 包,枚举 **router 可达的全部 N.py**(不是位置上的 primary `scripts[0]`/`site_packages.py:134`——多页型包有多个 crawler,只 backfill primary 会让其余 crawler 无 codec、§8 生产路径对那些路由失败),逐个**用新归纳重跑该路由的历史 capture** 生成同号 `N.codec.html`(**非**机械 `from_dict`——旧格式无规范形/残差/volatile 形状/derive 词汇表数据),各过 §7.3 掩码 round-trip + 双射门后落盘,并补齐 `manifest.crawlers[]` 指向每个同号脚本/codec;此后该包遵循追加纪律(再修复 = 新号)。
- **包级治理 meta(审查补全)**:现行 governance 绑定**单一** `template_meta`(`create_staging_package(template_meta=...)`、`change_plan` 读自 `template.meta`,`site_packages.py:159`)。多 codec 后,governance 改为读**被 promote 的那个 crawler 的 codec 配置块**作为该次变更的 meta(每次 promote 只动一个 crawler),`change_plan`/`semantic_policy` 取自该 codec;不再合成包级单一 meta。
- **生产读序(当前)**:生产/试运行加载 routed `N.py` 的同号 `N.codec.html`;缺 codec 即 fail-closed。共享 `contracts/template.json` 只是退休遗留产物,迁移时不机械翻译它;`migrate_package_to_codec` 必须用按 routed crawler 分组的历史 capture 重新归纳。
- **不可翻译的 eval derive**:backfill **大声失败**、要求 LLM 重写,不静默丢弃;
- 迁移测试以现存 books.toscrape 包为基准。

---

## 10. 模块映射与不做的事

| 模块 | 去向 |
|---|---|
| `lex.py` | 保留;增 codec 词法(洞/`data-wa--`转义)、惰性规范化器(runs)、**深度/偏移索引**(§5.0);不折叠空白保护集 = script/style/textarea/title/**pre**(pre 新增) |
| `induce.py` | §6 修订;输出 codec.html;`_emit_tag` 属性并集 |
| `extract.py` | 进化为 Plan 执行器(规范形定位、runs 切值、止损预算、残差同遍);`embedded.parse_named/flatten` 保留 |
| `assertions.py` | 与 extract 合并为单遍 `assert_extract`;状态机 §3.2;删 `LOW_CONFIDENCE` 短路 |
| `embedded.py` | `align` 接回管线(结构化匹配);投影表;解码链;`match` 保留 |
| `derive.py` | **eval 废除**(真实调用 `eval(expr,{"__builtins__":{}},dict(env))` at :25),词汇表 S-表达式求值;容差/策略保留 |
| `labels.py` | 退役(LLM 直接改 codec.html;`prune` 物理删除语义废除);活测试改写 |
| `render.py` | 重建渲染逐字回填;escape/sanitize 已移出该层(服务层视图另设) |
| `safety.py` | volatile 启发式降为"提议器";sanitize 移到服务层 |
| `model.py` | Hole 增 assert_depth/volatile/decode/结构化 derive_spec;to_hbs/sidecar 退役 |
| `store.py` | 退役(CAS 死代码;raw 去重归 storage_lifecycle future) |
| `tool.py` / `../tools.py` | §7.2 工具面 |
| `scripts/system/site_script_base.py` | `_render_rows` 走 Plan 缓存(运行时基类资产,非 `template_tree/` 内) |
| `site_packages.py` | promote 拒覆盖编号产物(§1.1);materialize 加双射门 + 写 `crawlers[]` 血缘(§7.3);per-crawler 迁移(§9.1) |
| `runtime_assertions.py` | 结构断言退役;**保留** `UnknownRoute`+`assert_route_resolved`(路由,§8) |

**不做**:不新建 `html_codec/` 模块;不每页调用 LLM(热路径零模型);不自动 relocate/promote(漂移只产证据,修复必须重进草稿与验收门);不新增 DB 表(codec 在包内,长期事实仍落既有 script/trial/capture/governance 行;manifest `crawlers[]` 血缘是包内文件,非新表);属性顺序规范化、CSS selector 引擎、视觉兜底(Skyvern 式)、**完整 DOM 树**(只建 §5.0 整数深度索引,不建对象图)均不进 v4。(`<pre>` 空白保留已纳入 §4.1。)

---

## 11. owner 决策记录 + 审查闭环

**owner 决策(v3,已落实)**:
1. **codec 路由布局** → codec 跟随 N.py、同号 `N.codec.html`、不可变追加式(§1.1/§1.4)。
2. **`<pre>` 空白** → 纳入保护集(§4.1)。

**第二轮深审(v4)三 blocker,均已在文档内消解**:
1. 零-DOM ↔ 结构断言矛盾 → §5.0 深度/偏移索引(整数侧表,非 DOM,非逐记录重解析);R8 诚实表述为两遍 O(n)(§5.2)。
2. JSON 载体残差双重计数 → 残差代数:不相交、最粗区域独占;载体=单一区域、洞 record-only、内 volatile 仅断言(§4.2/§4.3)。
3. 追加式不可变零强制 → promote 拒覆盖 + materialize 双射门 + manifest `crawlers[]` 血缘(§1.4/§7.3)。

should-fix 全部并入正文(跨字段相等断言 §3.3、per-crawler 迁移 §9.1、磁盘保留 §5.5、规范↔原文边界 §4.1、删例子里 url_patterns/page_required_selectors §1.1)。cite 订正若干。

**仍需 owner 知会(非阻塞,已按推荐落定,可推翻)**:R8 从"零结构单遍"软化为"分词+深度索引一遍 + 锚点切分一遍"(两遍 O(n),仍无 DOM 树、无逐记录重解析)——这是让 opaque/structure 断言可实现的最小代价。若不接受,则 R4/R5 的子树级断言无法兑现。

**文档至此 v4 final,可进 Phase 0。**

---

## 12. 实现原则(owner 标准,贯穿所有 Phase)

1. **功能不被破坏**:每步以 TDD 推进,既有行为有回归测试守护,全树 `make test` 绿才算完成;改公共数据结构(如 `Hole`/`Tok`)必须全仓搜消费者并一并更新。
2. **优雅完美、尽可能紧致**:代码以最小、最清晰的形式表达意图;优先删繁就简,不堆叠特例。
3. **可以大幅度重构**:不为向后兼容保留丑陋分支或死代码;需要时直接重写模块、改数据模型(如 `derived_from`/`derive_fn` → 单一 `derive` S-表达式),旧形态不留残影。
4. **不留兼容垃圾**:被取代的字段/函数/分支立即移除而非旁置;退役一个面时同步改其测试(见各 Phase 退出条件)。
5. **安全优先于便利**:不接受任意可执行表达式(`eval` 已废,改封闭词汇表 §3.3);不静默丢弃页面字节(volatile 只提议不删除 §3.5)。

---

## 13. 实现状态(2026-06-21 更新,当前工作树)

当前实现已从"每包共享 codec/contract"推进到 per-crawler codec 生命周期;本节记录已由代码、测试与本机 profile 覆盖的事实。

| 内容 | 当前状态 |
|---|---|
| Phase 0 引擎纠错(属性并集/注释成洞/volatile 不删/URL 保护/引号保真/变长迭代器/嵌套断言/Myers/eval→词汇表) | ✅ 已落地 |
| Phase 1 规范形匹配 + 单遍 `assert_extract` + 首缺即 drift + `route_mismatch`/`extract_incomplete` + 废置信度闸门 | ✅ 已落地 |
| Phase 2 codec.html 无损序列化 + `data-wa--` scope + 深度/偏移索引 + opaque/structure/self/none/extract=false 阶梯 | ✅ 已落地 |
| D2 per-crawler 生命周期 | ✅ `N.py` ↔ `N.codec.html` 同号并列;materialize 双射 + 样本 round-trip;promote 拒覆盖编号产物;manifest `crawlers[]`/`supersedes`;router→N.py→同号 codec;router 返回包内相对 `N.py` 或包内绝对路径均按 package root 规范化 |
| D1 生产唯一提取器 | ✅ codec 包使用 routed codec `assert_extract`;结构断言由 codec drift 承担;custom table 自管存储也从 codec record 投影;production/staging/package runtime/worker trial 均按 routed same-number script 选择 codec;`runtime_assertions` 只保留 route/record/artifact/render guard |
| D5 残差与 round-trip | ✅ `assert_extract` 同遍产 residual/masks/quality;materialize 验证掩码版 byte-exact;残差有序不相交校验;codec raw-bytes fallback 使用 `surrogateescape` 且 residual 插入/替换字节统计按可逆 UTF-8 计数,避免非 UTF-8 字节被静默吞掉或多字节文本被低估 |
| R2 JSON 结构化 | ✅ 常量路径断言、变量投影、键序无关、数字 token 保真、双重 decode、JSON token/string holes、JSON 内 volatile path;`embedded_align` 的 `data_paths`/`path_fields`/`string_parts`/`volatile_paths` 类型与闭合关系已纳入 materialize fail-closed 校验 |
| R3/R5 边界与 authoring fail-closed | ✅ 嵌套迭代器按同层级 item lead 切分,内层同前导锚不截断外层 item,同时保留 HTML 隐式 `<li>` 兄弟切分;codec config/`holes` 元数据、block 配对、`data-wa--assert-depth`/`extract`/`min-count`/`max-count` 非法值均 fail-closed;`count` 的 observed max 不限制生产页,仅显式 `data-wa--max-count` 触发运行期 `too_many_items` drift |
| D6 派生/跨字段关系 | ✅ eval 已废;封闭词汇表 S-表达式;`record_asserts` store-both equal;numeric/normalized/regex 容差 |
| Phase 6 工具面 | ✅ `induce_page_codec`/`assert_codec`/`render_codec_preview` 注册;region_digest 稳定结构地址;旧 `induce_page_template`/`assert_page_against_template` 别名移除;工具描述要求同号 `N.codec.html` |
| Kadoa 验收门 | ✅ repair/regenerate approval 前按 manifest lineage 找 superseded 历史记录,用 candidate routed codec 重提取历史 artifact,逐记录 diff;`schema_migration`/key migration 逃生门已接入 |
| 既有包迁移 | ✅ `migrate_package_to_codec` 按 routed crawler 的历史 capture 重新归纳并 backfill 同号 codec;单/多 crawler 均要求 per-crawler 历史 capture,迁移后补 `manifest.crawlers[]` 并清理退休 shared artifacts,生产读取不再隐式回退 template.json |
| §9.1 包级治理 meta | ✅ `change_plan` 作为 codec governance 元数据保留并写入 `SiteAiPackage.change_plan_json`;非 primary crawler 修复时按唯一 `supersedes` 选择该 crawler 的 codec meta;真实 DB materialize 对多个 superseded crawler fail-closed,避免一个 package scalar meta 代表多次变更;`TemplateContractMeta` 验证只接收契约字段,不被 governance-only 字段放宽 |
| R8 机制 | ✅ Plan 内容哈希 LRU、codec source 缓存、script module path/mtime/size 缓存、作用域内锚点 prefix 唯一性预算 + 全字面复核、预编译 JSON path 投影扫描、同遍残差、wrapper plan 缓存已落地; routed `N.py`→`N.codec.html` 的 >1MB JSON 热路径测试证明 Plan 复用、不走 full JSON parse、不走 render+diff;真实 artifact profile 已覆盖多 MB 全页与大 JSON 载体(见下方 R8 证据) |
| §5.5 codec 保留/GC | ✅ `prune_superseded_crawler_artifacts` 已接入 background maintenance 的 `site_ai_crawler_artifact_gc` 任务;按 manifest lineage 保留最近 K 个 superseded 祖先,`WEBARCHIVER_SITE_AI_CRAWLER_ARTIFACT_GC_KEEP` 可配置 |
| review/API 治理面 | ✅ production review 与人工 review API 输出 `codec_contracts`/`crawler_artifacts`,不再暴露旧 package-level `contract.routes` |

**最终完成审计(2026-06-21,当前工作树)**:

- **R1 页面全量覆盖 / D5 byte-exact**:变化文本、属性、注释、doctype、PI、raw script、meta 属性与部分存在属性均由 `induce` 产洞并由 `assert_extract + render + residual` 重建;`test_residual_reconstructs_varying_non_dom_tokens_and_attrs`、`test_residual_reconstructs_a_prettified_page_byte_exact`、`test_residual_algebra_rejects_overlapping_or_out_of_range_spans` 覆盖无静默丢失、掩码外 byte-exact 和残差代数。
- **R2 JSON/str 结构化 / D6 decode**:JSON 载体常量路径 drift、变量投影、键序无关、number token 保真、JSON token/string holes、volatile path、两层 decode chain 与第三层停止均有测试覆盖;大 JSON hot path 由投影扫描证明不走 full parse。
- **R3 不定个数标签**:iterator 运行期覆盖 0 项、too_few、显式 max、observed max 不封顶、嵌套同 lead;authoring 端 unanchored iterator/optional/scope fail-closed。
- **R4/D4 严格断言**:首个缺失锚即 drift,K miss route_mismatch,2 样本仍 assert,篡改固定 script/footer drift,foreign page route_mismatch,required slot absent extract_incomplete;旧 confidence 只保留为元数据。
- **R5/D3/D6 LLM 局部能力**:opaque、assert-depth structure/self/none、extract=false、volatile/default/derive/record_asserts 均经 codec 语法、Plan 编译、materialize governance 与运行期测试覆盖;非法 scope 控制、非法 record_asserts/derive/volatile/schema 字段 fail-closed。
- **R6/D2 单文件同号产物**:`N.py` ↔ `N.codec.html` 同号并列;materialize 双射、promote 拒覆盖编号产物、manifest `crawlers[]/supersedes`、迁移和 review/API 输出均按 per-crawler codec。
- **R7/R8 执行模型**:`assert_extract` 同遍断言+提取+残差;Plan 内容哈希 LRU、codec source cache、script module cache、锚点 prefix 预算、JSON path 投影预编译均有回归测试;生产 capture 不走 render+diff。
- **D1/§8 生产接线**:production/staging/custom_table/package runtime/worker trial 均按 router 选出的 same-number `N.py` 加载同号 codec;平台在真实 `Session` 下从 capture artifact 重跑 codec 并用 codec `extracted` 覆盖脚本 payload;`runtime_assertions` 只保留 route/record/artifact/render guard,结构断言由 codec drift 承担。
- **§7.3 治理门 / Kadoa**:materialize schema/round-trip/残差/双射 fail-closed;Kadoa approval 通过 manifest lineage 和 candidate routed codec 重提历史 artifact,支持 schema/key migration,拒绝缺 artifact、coverage down、candidate drift 和错误 baseline。
- **§9.1 迁移 / 旧语义清理**:迁移必须按 routed crawler 的历史 capture 重新归纳同号 codec,不机械翻译 `template.json`;生产缺同号 codec fail-closed。`rg` 审计确认旧 `template.json` 只剩退休 artifact 清理/迁移测试,旧 `induce_page_template`/`assert_page_against_template` 只剩负向测试,`page_required_selectors` 只剩文档/prompt 禁止项。
- **R8 真实 profile 证据(2026-06-21,本机 artifact 复跑)**:
  - 大 JSON 载体: `.artifacts/get-artifacts/05/05b245ee7170a20ef667d132b3c665a18a9604dd6c3ffedd07184bf0dc2fe330.html` 派生的 routed package,`page_bytes=772040`,`status_counts={"ok":7}`,`round_trip_ok=true`,`extract_mean_seconds=0.4124353482787098`,`extract_p95_seconds=0.43284076801501215`,`tracemalloc_peak_bytes=9374999`,`residual_bytes_mean=511108.0`。
  - 4.36 MB 全页字面量: `.artifacts/storage/get-artifacts/d6/d6221912909ed636a7690d8cbec824c46ffa262cbb9bec998a7d26c8936dfb01.html` 派生的 routed package,`page_bytes=4360924`,`status_counts={"ok":7}`,`round_trip_ok=true`,`extract_mean_seconds=2.424264830998644`,`extract_p95_seconds=2.4583745319978334`,`tracemalloc_peak_bytes=80108398`,`residual_bytes_mean=0.0`。该用例曾暴露 root 大字面锚扫描退化;当前实现以 raw `startswith` fast path 修正,并由 `test_large_exact_root_literal_does_not_scan_canonical_anchor` 防回归。
  - 复跑命令形态:`python3 -m webarchiver.main codec-hot-path-profile --package-dir /tmp/webarchiver-r8-profile/<case>-package --script-path /tmp/webarchiver-r8-profile/<case>-package/0.py --html-file /tmp/webarchiver-r8-profile/<case>.html --iterations 7 --warmup 2 --verify-round-trip`。注意:profile 的 `load_seconds` 是冷启动读/编译成本,非每页 capture 热路径;4.36 MB 全页用例当前冷加载约 22.92s,若未来把超大单字面 codec 作为常见形态,可继续优化编译/加载路径,但不影响每页 capture 热路径承诺。
