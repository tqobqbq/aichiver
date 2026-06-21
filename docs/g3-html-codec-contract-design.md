# G3 HTML Codec：一个 HTML 文件同时承载强 assert、提取与渲染

状态：设计纪要（提案）。
最后更新：2026-06-07。

本文记录对 `docs/g3-template-wrapper-render-extraction-design.md` 的进一步收敛：最终 promoted 的页型级产物只保留一个 `codec.html`。raw samples、DOM/JSON 临时树、LLM evidence、directives 草稿、generated spec 草稿都只是中间产物，不进入最终包。

## 0. 一句话

`codec.html` 是一个 HTML-like 源文件，编译后得到同一个页面 codec：

```text
assert_extract(codec, page_html) -> ok|drift|route_mismatch|low_confidence + data
render(codec, data) -> html
```

它只负责三件事：

1. 强 assert 页面结构，防止漂移。
2. 从页面提取 transient data。
3. 用 data 渲染回页面。

它不负责存储策略。LLM 生成的 `N.py` 拿到 data 后，自行决定写 custom table、artifact、append-only row、upsert、多表拆分、部分字段保存或完全不保存。

## 1. 边界

目标不是 wire-byte 级原样回放。空白、注释、属性顺序、HTML serializer 差异都不重要，只要不影响渲染界面和提取契约。

目标也不是保存所有每页变化。每页长期只应保存 LLM/脚本认为真正有意义的数据。无意义变化应被 ignore、default、derived 或 volatile drop。

最终 promoted 的页型级产物：

```text
contracts/codec.html
```

运行时可以按 codec hash 缓存 compiled matcher / renderer / JSON accessor，但这些都是可重建缓存，不是 source of truth。

## 2. 为什么最终是 HTML，而不是 JSON

HTML 对人最可审查：它本身就是渲染骨架。审查者看到的就是未来会渲染的页面结构，而不是需要脑内映射回 HTML 的 JSON 树。

JSON 仍可作为 codec 内部的复杂配置载体，但不是最终主格式。推荐分层：

- 局部、贴在节点上的规则用 `data-wa-*`。
- 全局或复杂规则放进 inert script。

```html
<script type="application/webarchiver+codec" id="__wa_codec">
{
  "schema": "webarchiver-html-codec-v1"
}
</script>
```

`application/webarchiver+codec` 是 codec 源文件的一部分，默认不渲染到最终页面。

## 3. 原网页 `data-wa-*` 的简单转义

`codec.html` 不是真正要直接给浏览器执行的网页，而是 WebArchiver 的 HTML-like 源文件。因此原站点如果本来就有 `data-wa-*` 属性，可以用最简单的反斜杠转义。

规则：

```text
data-wa-*   = WebArchiver 控制属性
\data-wa-*  = 原网页属性，在 codec 源文件中转义保存
```

原网页：

```html
<div data-wa-id="site-owned" class="card">...</div>
```

codec 源文件：

```html
<div data-wa-node="n17" \data-wa-id="site-owned" class="card">...</div>
```

渲染输出：

```html
<div data-wa-id="site-owned" class="card">...</div>
```

实现要求：

- codec 编译器第一步必须是 token-aware parser，不能一开始就依赖会重序列化属性名的普通 DOM serializer。
- 编译后执行 live page assert/extract 时可以使用 DOM parser，因为 live page 不会带 `\data-wa-*` 这种 codec 转义属性。
- 渲染时剥离所有未转义的 `data-wa-*` 控制属性。
- 渲染时把所有 `\data-wa-*` 恢复成原始 `data-wa-*`。
- 默认不渲染 `application/webarchiver+codec` 脚本。

这比把原属性塞进 base64 JSON 更简单，也更适合人工 diff。

## 4. assert 是默认强开启，不靠 `data-wa-*` 开启

`data-wa-*` 不是用来开启 assert 的。assert 默认存在；`data-wa-*` 只用来命名字段、放松默认、改变边界或补充规则。

默认 assert 从归纳结果生成，至少包括：

- 页型：URL pattern、root shape、required landmarks。
- 节点身份：tag、稳定 class token、稳定属性、父子关系、祖先链、必现性。
- 固定文本锚点：稳定可见文本做 normalized match。
- 字段槽：字段 selector/path 可达、必填性、类型、长度包络、取值包络、allowed ancestors。
- 迭代器：item 模板、最小数量、最大数量或无限数量、item 内字段覆盖率。
- script carrier：指定 script 存在、type/id 匹配、body 可按预期解析。
- JSON：required path 存在、constant path 保持不变、variable path 类型/范围正确。
- opaque 边界：如果 LLM 声明只看 self，就绝不因为 children 变化报 drift。

默认忽略：

- 空白差异。
- 注释差异。
- 属性顺序差异。
- 被识别为随机/volatile 的 id、nonce、csrf、实验桶等。

## 5. 局部控制属性

控制属性应保持小而明确。复杂、跨节点、跨字段规则放到 `application/webarchiver+codec` 中，不要把属性字符串做成大杂烩。

核心属性建议：

```text
data-wa-node="n42"                         稳定节点 id，供 LLM directives 引用
data-wa-field="title"                      字段名 / placeholder 绑定
data-wa-source="text|html|attr:name|json"  提取来源
data-wa-required="true|false"              节点或字段是否必需
data-wa-extract="true|false"               是否返回该值
data-wa-render="true|false"                是否用于渲染
data-wa-assert-depth="deep|structure|self|none"
data-wa-ignore-children="true|false"
data-wa-repeat="items"                     iterator 字段名
data-wa-min-count="0"
data-wa-max-count="*"
data-wa-type="text|int|decimal|date|url|json|html"
data-wa-match="exact|normalized|contains|regex|numeric"
data-wa-must-contain="..."
data-wa-volatile="true|false"
data-wa-derived-from="field1,field2"
data-wa-derive="pure expression id"
```

## 6. Opaque / shallow subtree：只 assert 容器，不管子树

必须支持 LLM 说：“这个节点必须存在，但它下面的所有变化我都不关心。”

例子：

```html
<a
  class="promo"
  data-wa-node="n12"
  data-wa-required="true"
  data-wa-assert-depth="self"
  data-wa-extract="false"
>
  {{@opaque}}
</a>
```

语义：

- 只 assert `a.promo` 自身存在。
- 不 assert children。
- 不从 children 提取字段。
- children 再怎么变化也不算 drift。
- 渲染时使用 codec 默认子树、空子树或命名默认值，由 renderer 对 `{{@opaque}}` 的编译策略决定。

深度模式：

```text
deep       assert 当前节点并递归 assert 可检查 children
structure  assert child tag/container 骨架，忽略文本和具体值
self       只 assert 当前节点身份和稳定属性
none       当前节点/subtree 不参与 assert
```

这覆盖此前讨论的场景：`a` 标签下有很多 `b`，`b` 的内容变化很大，但 LLM 决定只要求有一个 `a`，完全不管 `a` 下任何东西。

## 7. 提取与 assert 必须同源

提取和 assert 不能是两套实现。assert 本质是“提取前后的结构和字段约束”。同一个 compiled plan 应同时完成 assert 与 extract。

接口：

```text
assert_extract(codec, page_html) -> AssertExtractResult
```

返回示例：

```json
{
  "status": "ok",
  "page_type": "product_detail",
  "data": {
    "title": "Camera A",
    "price": "199.00"
  },
  "diagnostics": [],
  "quality": {
    "required_field_coverage": 1.0,
    "assertion_count": 57,
    "extracted_field_count": 2
  }
}
```

`data` 只是 transient data，不暗示任何存储形态。`N.py` 可以存一部分字段、扩展字段、拆成多行、多表 join、写 artifact、或完全忽略。

## 8. 渲染语义

同一个 `codec.html` 也是渲染模板。洞位使用 placeholder：

```html
<h1 data-wa-field="title">{{title}}</h1>
<p class="price" data-wa-field="price">{{price}}</p>
```

渲染时：

- 从调用方传入的 data 填 placeholder。
- 渲染前计算 derived fields。
- 对 defaulted holes 使用默认值。
- 对 `html` 类型字段强制 sanitize。
- 剥离未转义 `data-wa-*` 控制属性。
- 恢复 `\data-wa-*` 原网页属性。
- 剥离 codec-only script。

如果 placeholder 没有字段或表达式绑定，编译失败，除非它是保留标记：

```text
{{@opaque}}
{{@drop}}
{{@default:name}}
```

## 9. script、字符串与 JSON

script 不能简单丢弃。很多站点的真实数据在 script 中，尤其是 JSON-LD、Next.js、hydration state。

支持 carrier：

- `<script type="application/ld+json">`
- `<script id="__NEXT_DATA__" type="application/json">`
- `<script type="application/json">`
- `window.__INITIAL_STATE__ = {...};`
- handler 能识别的 script 字符串内 JSON。

JSON carrier 例子：

```html
<script id="__NEXT_DATA__" type="application/json" data-wa-json-source="next">
{
  "props": {
    "pageProps": {
      "product": {
        "title": "{{title}}",
        "price": "{{price}}",
        "csrf": "{{@drop}}"
      }
    }
  }
}
</script>
```

默认 JSON assert：

- carrier selector 必须存在。
- carrier 必须可解析为 JSON 或 recognized assigned JSON。
- constant paths 必须仍等于 codec 模板。
- required variable paths 必须存在。
- variable values 必须满足类型/长度/范围。

编译器应把 JSONPath / JSON Pointer 风格规则编译成直接路径访问器。热路径禁止反复解释 JSONPath 字符串。

普通 JS：

- 稳定代码作为 template/default render 内容。
- 只提取显式绑定字段的字面量。
- volatile 字面量 drop/default。
- 不承诺恢复运行时行为，因为 JS 行为依赖 live API、时间、随机数、浏览器状态和用户状态。

## 10. 强 assert 层级

assert 要比“selector 存在”强得多，是 G3 防漂移闸门。

推荐层级：

```text
route/page-shape
  URL pattern、root landmarks、required containers、content type

node identity
  tag、稳定 class token、稳定 attrs、ancestor chain、sibling context

fixed anchors
  normalized fixed text、required labels、关键 heading、稳定按钮

field slot
  selector/path reachable、value present、type、length/range、match mode

iterator
  min/max count、item shape、item field coverage、allowed empty policy

JSON/script
  carrier exists、parse ok、required paths、constant path equality、value types

opaque boundary
  self/structure/deep/none 边界必须被严格遵守
```

失败状态：

```text
ok
route_mismatch      错页型，root anchors 或 required landmarks 缺失
drift               页型对，但结构/字段/iterator/json path 漂移
low_confidence      样本不足或归纳不稳定，不允许上线
extract_incomplete  页面结构通过，但必填提取值不满足策略
```

诊断必须指向 `data-wa-node` 和 field，而不是只给 raw offset：

```json
{
  "status": "drift",
  "diagnostics": [
    {
      "node": "n31",
      "field": "price",
      "kind": "field_slot",
      "reason": "json_path_missing",
      "expected": "$.props.pageProps.product.price"
    }
  ]
}
```

## 11. 最高性能提取路径

`codec.html` 是源格式，不是热路径解释格式。热路径必须跑 compiled plan。

编译链路：

```text
codec.html
  -> token-aware codec parser
  -> assertion plan
  -> extraction plan
  -> render plan
  -> optional Python/code object cache keyed by codec hash
```

执行要求：

- live HTML 只 parse 一次。
- 同一次 traversal 尽量同时完成 assert 和 extract。
- CSS/XPath selector 只编译一次。
- JSON accessor 只编译一次。
- 每个 script JSON carrier 只 parse 一次。
- 稳定 class/attr matcher 预编译。
- renderer 编译成 literal segments + value lookups。
- compiled plan 用 codec hash 缓存；codec 变化即失效。

最终 promoted artifact 仍然只有 `codec.html`。compiled cache 可删除、可重建。

## 12. 告知 LLM 的工具流

LLM 默认不拿 raw HTML。它拿 compact、适合决策的 codec view，然后返回 directives。

### 12.1 `induce_html_codec`

输入：

```json
{
  "apex_hostname": "example.com",
  "apex_domain_id": 123,
  "limit": 12,
  "page_type_hint": "product_detail"
}
```

返回给 LLM：

```json
{
  "status": "ok",
  "page_types": [
    {
      "page_type": "product_detail",
      "sample_count": 12,
      "confidence": 0.91,
      "codec_preview": "<main data-wa-node=\"n1\">...</main>",
      "assert_summary": {
        "required_nodes": 38,
        "field_slots": 7,
        "iterators": 2,
        "json_sources": 1,
        "opaque_subtrees": 0
      },
      "fields": [
        {
          "node": "n2",
          "candidate_name": "h1",
          "samples": ["Camera A", "Camera B"],
          "default_policy": "extract",
          "assert": {"required": true, "min_length": 2}
        }
      ],
      "containers": [
        {
          "node": "n12",
          "selector": "a.promo",
          "child_variation": "high",
          "recommended_directives": ["assert_self_only", "set_extract_false"]
        }
      ],
      "volatile_candidates": [
        {"node": "n18", "reason": "random_id"}
      ],
      "directive_ops": [
        "rename_field",
        "set_extract",
        "ignore_subtree",
        "assert_self_only",
        "set_assert_depth",
        "set_repeat_bounds",
        "require_text",
        "set_match_mode",
        "drop_field",
        "derive_field",
        "mark_json_path"
      ]
    }
  ]
}
```

### 12.2 LLM directives

LLM 不直接改 Python，也不直接改 raw 文件，而是返回 directives。

示例：

```json
[
  {
    "op": "assert_self_only",
    "node": "n12",
    "reason": "promo children are variable recommendation noise"
  },
  {
    "op": "set_extract",
    "node": "n12",
    "value": false
  },
  {
    "op": "rename_field",
    "node": "n2",
    "field": "title"
  },
  {
    "op": "set_repeat_bounds",
    "node": "n20",
    "min": 0,
    "max": "*"
  },
  {
    "op": "require_text",
    "node": "n44",
    "text": "Add to cart",
    "match": "normalized"
  }
]
```

### 12.3 `revise_html_codec`

输入：

```json
{
  "codec_id": "draft-product-detail",
  "directives": []
}
```

返回：

```json
{
  "status": "ok",
  "changed_nodes": ["n12", "n2", "n20"],
  "codec_preview": "<main data-wa-node=\"n1\">...</main>",
  "warnings": []
}
```

### 12.4 `validate_html_codec`

staging / promote 前必须验证。

返回：

```json
{
  "status": "ok",
  "assert_pass_rate": 1.0,
  "required_field_coverage": 0.98,
  "render_placeholders_resolved": true,
  "compiled": true,
  "estimated_hot_path": {
    "html_parses": 1,
    "json_parses_per_carrier": 1,
    "selector_cache": "compiled"
  },
  "drift_risks": []
}
```

验证失败时，draft codec 仍是临时产物，不允许 promote。

## 13. 完整例子

```html
<!doctype html>
<html data-wa-codec="v1">
<head>
  <title data-wa-field="page_title">{{page_title}}</title>
  <script type="application/webarchiver+codec" id="__wa_codec">
  {
    "schema": "webarchiver-html-codec-v1",
    "normalize": ["whitespace", "comments", "attribute_order"],
    "defaults": {
      "assert_depth": "deep",
      "extract": "holes_only"
    }
  }
  </script>
</head>
<body>
  <main class="product" data-wa-node="n1" data-wa-required="true">
    <h1 data-wa-node="n2" data-wa-field="title" data-wa-required="true">{{title}}</h1>
    <p class="price" data-wa-node="n3" data-wa-field="price" data-wa-type="decimal">{{price}}</p>

    <a
      class="promo"
      data-wa-node="n4"
      data-wa-required="true"
      data-wa-assert-depth="self"
      data-wa-extract="false"
    >{{@opaque}}</a>

    <ul class="related">
      <li data-wa-node="n5" data-wa-repeat="related" data-wa-min-count="0" data-wa-max-count="*">
        <span data-wa-field="related_title">{{related_title}}</span>
      </li>
    </ul>

    <script id="__NEXT_DATA__" type="application/json" data-wa-json-source="next">
    {
      "props": {
        "pageProps": {
          "product": {
            "title": "{{title}}",
            "price": "{{price}}",
            "csrf": "{{@drop}}"
          }
        }
      }
    }
    </script>
  </main>
</body>
</html>
```

编译器解读：

- assert `main.product`、`h1`、`p.price`、related list shape、`__NEXT_DATA__` JSON carrier。
- 对 `a.promo` 只 assert self，完全忽略 children。
- 提取 `title`、`price`、`related[*].related_title`。
- 丢弃 `csrf`。
- 用调用方传入 data 渲染页面。
- 渲染时剥离 `data-wa-*` 控制属性，并恢复 `\data-wa-*` 原网页属性。

## 14. 当前 WebArchiver 的实现映射

该方案应演进现有 `src/webarchiver/site_ai/template_tree/`，不是推翻重写。

建议新增模块：

```text
src/webarchiver/site_ai/html_codec/
  codec_model.py       # codec source model + directives
  parse_codec.py       # token-aware codec.html parser，支持 \data-wa-* 转义
  induce.py            # samples -> draft codec.html + compact LLM view
  revise.py            # directives -> revised codec.html
  compile.py           # codec.html -> assert/extract/render plans
  execute.py           # hot path assert_extract/render
  validate.py          # trial validation + diagnostics
```

site package 最终只 promote：

```text
contracts/codec.html
```

`N.py` 加载 codec，调用 `assert_extract()`，然后自行决定存储。codec 不 import DB model，不写表，不知道 append/upsert/custom_table/artifact。

## 15. 最终设计纪律

只有一个页型级 source of truth：

```text
codec.html
```

它同时包含渲染骨架、提取绑定和强 assert 默认语义。LLM 只能通过 directives 命名字段、放松边界、ignore 子树、调整 iterator、标记 JSON path 或派生字段。存储策略完全留在生成脚本 `N.py` 中。
