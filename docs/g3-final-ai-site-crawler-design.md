# G3 最终方案：AI 生成 apex 级站点爬虫系统

最后更新：2026-06-01（**2026-07 状态标注**）

> **文档角色**：本文是主线三的**设计哲学与初始蓝图**，其中 §1/§2 哲学、§5 语义策略、§6 assert 分类、§12 冻结、§15 拒绝生成仍然有效并已落地。以下小节的**具体方案已被后续实现取代**，正文内联标注：§3 包结构（实际形状见 `docs/examples/route-package-tree.md`）、§3.2 Git approved-tag 治理、§4.1 写工具、§7.1 触发阈值、§7.5 异构审查（远期）、§11 里程碑审查、§13 自治 daemon（部分）。权威的生成/权限设计见 `docs/g3-site-ai-cli-agent-permission-lease-design.md`。

## 1. 目标

G3 的目标不是让通用 Agent 每次临场浏览网页，也不是继续保存整页 HTML 后再做摘要，而是：

> 当某个 apex domain 值得被脚本接管时，让 LLM 生成一个 apex 级站点爬虫包。该包可以包含多个脚本、模板、断言、笔记、审查记录和可选自治进程；运行后默认只保存 LLM 判定为有用的结构化 `record_view`，并用脚本内模板把数据渲染回人可读页面。

核心目标：

1. **极致减少存储**：脚本接管后的站点默认不再永久保存 raw HTML；只保存去模板后的有效数据。正文如果是有效数据，必须保存。
2. **LLM 决定数据边界**：广告、上下页链接、推荐位等即使变化，也不一定是数据；是否保存由 LLM 在脚本生成/修复时判断。
3. **强结构断言**：脚本不只检查字段非空，还要检查字段来源的 HTML 标签结构和外围标签结构是否仍然可信。
4. **脚本可自由存储和演进**：脚本可以使用全局 URL / capture / artifact 路径，也可以自建表；可以保存图片、CSS、JS、小图标等 artifact 以保证渲染完整；也可以只做 URL 去重、甚至拒绝生成。
5. **审查后上线**：脚本生成后先在 staging 连续成功抓取 10 个 URL，全部 assert 通过后进入人工/LLM 审查；审查通过才上线。
6. **最终可自治**：成熟 apex 可以进化成独立进程，自己在目标站点检索主题、维护自有队列和存储，不再经过主 frontier 调度。

## 2. 关键设计原则

### 2.1 只存 `record_view`，不做三层视图

对脚本接管的站点，后续抓取默认只保存：

```text
record_view = LLM 判定为有效的数据，包括正文、字段、必要链接、必要 artifact 引用等
```

不再永久保存：

- raw HTML；
- 单独 content_view；
- 重复模板框架；
- 导航、页脚、广告、侧栏、推荐、上下篇等 LLM 判定为噪声的内容。

生成脚本前已经存在的 bootstrap raw capture 不处理、不删除。没有脚本接管的站点仍然走默认 Wayback-like capture / artifact 路径。

### 2.2 正文属于有效数据

“极致省存储”和“保存正文”不冲突。省的是重复模板和无用框架，不是正文。

如果 LLM 判断正文、表格、代码块、章节、正文图片等是去模板后的有效数据，就必须保存到 `record_view` 或 artifact 引用中。

### 2.3 模板属于脚本包，不按页存

渲染方式：

```text
rendered page = script template + record_view
```

模板可以在 apex 文件夹内作为 HTML/Jinja/自定义渲染函数存在。模板不按页重复存储；同类页面共享模板，因此每页只存有效数据。

### 2.4 LLM 是站点数据生命周期设计者

LLM 不只是生成抽取代码，还要决定：

- 是否值得生成脚本；
- 保存哪些字段；
- 正文/图片/CSS/JS 是否保存；
- 使用全局表还是自建表；
- 是否使用全局 URL 表；
- 是否使用 capture -> artifact 路径；
- 是否需要新表；
- 旧数据是否覆盖、保留、复制、迁移或忽略；
- 是否需要重爬；
- 遇到未知路由或 assert 失败后如何修改脚本。

这些决策必须以 change plan / manifest / contract 的形式对审查者可读。

## 3. apex 级包结构

一个 apex domain 对应一个文件夹。文件夹下可以有多个脚本，而不是一个 apex 只能有一个 Python 文件。

> **已被取代**：实际落地的包形状是 `manifest.json + router.py + 编号 N.py + 同号 N.codec.html`（见 `docs/examples/route-package-tree.md` 与 `site_ai/package_materialization.py`）。没有独立的 `render.py`/`assertions.py`/`contracts/extraction_contract.json`/`templates/`/`prompts/`/`notes/`/`reviews/` 目录；契约字段现存于 codec meta 块 `TemplateContractMeta`（`site_ai/contracts.py`），不是单独 JSON 文件。下面的建议结构按写作原样保留。

建议结构：

```text
site_packages/<apex>/
  manifest.json
  router.py
  render.py
  assertions.py
  contracts/
    extraction_contract.json
  scripts/
    article.py
    list_page.py
    search_page.py
    storage.py
    migrations.py
  plans.py                      # 可选，主动抓取入口（full/incremental），见 §13
  templates/
    article.html
    list_page.html
  prompts/
    local_prompt.md
  notes/
    local_notes.md
    route_notes.md
    known_failures.md
  reviews/
    review_history.jsonl
  quality_cases.jsonl
  change_log.jsonl
```

### 3.1 必备文件

| 文件 | 作用 |
|---|---|
| `manifest.json` | 声明脚本、路由、表、自建资源、artifact 策略、自治配置、版本、状态 |
| `router.py` | URL 到子脚本/页面类型的路由 |
| `render.py` | 用系统内数据渲染页面，审查页和用户查询都调用它 |
| `assertions.py` | 强 HTML 结构 assert、record assert、render assert |
| `contracts/extraction_contract.json` | LLM 生成的抽取契约：语义策略、结构断言、record schema、失败策略 |
| `change_log.jsonl` | 记录 LLM 每次生成/修改/迁移的意图与结果 |
| `quality_cases.jsonl` | 失败样本或回归样本，不保存完整 raw HTML |

### 3.2 Git 管理

apex 文件夹、全局笔记、脚本、模板、prompt、contract、change plan、review 记录都可以用 Git 管理。

原则：

- Git 管代码/模板/笔记/契约/审查记录；
- 不把 record 数据放入 Git；
- LLM 每次生成或修改产生一个 commit；
- 连续 trial 成功后标记 candidate；
- ~~审查通过后打 approved tag；生产只允许运行 approved tag~~（**已被取代**：晋升不靠 git tag，而是包生命周期状态 + apex `route_script_id`；`site_ai/gitops.py` 只做 snapshot/diff/baseline，无 tag 校验）；
- 审查页展示 candidate 与上一个 approved 之间的 diff。

Git 也用于 LLM 笔记：LLM 可以自由增删改本地笔记和全局笔记，人也可以处理；历史由 Git 保留，错误笔记可回滚。

## 4. LLM 工具箱

prompt 中应明确告诉 LLM 它可以调用这些工具，并且可以自由决定是否使用。

> **已被取代**：实际 MCP 工具面是**只读证据 + codec 计算**（`site_ai/tool_catalog.py`），没有写主 artifact 表 / 写全局 URL 表 / 写全局笔记等写工具；笔记侧只有只读 `read_notes`。下列写工具设想未采用。

### 4.1 数据与站点工具

- 查询该 apex 的 URL 列表；
- 查询该 apex 的 capture；
- 查询该 apex 的 artifact；
- 查询脚本自有表；
- 查询系统表；
- 访问目标网站；
- 抓取额外样本；
- 写主 artifact 表；
- 走 capture -> artifact 路径；
- 写全局 URL 表；
- 创建或修改自建表；
- 写脚本文件；
- 写本地笔记；
- 写全局笔记；
- 输出拒绝生成决策。

工具应支持分页、采样、计数、摘要，避免一次拉取超大 apex 的全量数据进入上下文。这里的边界是工具形态限制，不是限制 LLM 决策自由。

### 4.2 人类 prompt 接口

网站 UI 应提供：

1. 修改全局生成 prompt；
2. 要求 LLM 为某 apex 生成脚本；
3. 审查脚本时给出修改指示；
4. 遇到未知路由或失败时追加人类说明；
5. 查看和修改全局/站点笔记。

### 4.3 笔记

LLM 可以记录：

- 只影响当前 apex 的本地笔记；
- 影响未来所有脚本生成的全局笔记。

LLM 可以选择增、删、压缩、渐进式披露。人也可以处理。建议 Git 记录笔记历史，避免错误全局笔记长期污染后续生成且不可追踪。

## 5. 抽取契约：Extraction Contract

LLM 生成脚本时，不只生成代码，还必须生成“为什么这样抽是对的”的契约。

`extraction_contract.json` 建议包含：

```json
{
  "routes": [
    {
      "name": "article_detail",
      "url_patterns": ["/posts/*", "/article/*"],
      "page_shape": "article_detail_shape",
      "extractor": "scripts/article.py",
      "renderer": "templates/article.html"
    }
  ],
  "record_schema": {
    "record_type": "article",
    "required_fields": ["source_url", "title", "body"],
    "optional_fields": ["author", "published_at", "images", "tags"],
    "key_fields": ["source_url"]
  },
  "record_identity": {
    "source_url_field": "source_url",
    "render_key": "source_url",
    "url_to_record_cardinality": "one | many | none",
    "upsert_policy": "replace_latest | keep_versions | merge_fields | llm_decides"
  },
  "semantic_policy": {
    "useful_data": [
      "main article title",
      "published time",
      "author if present",
      "full body text",
      "inline images that are part of the article",
      "tables or code blocks inside the article"
    ],
    "noise_even_if_variable": [
      "ads",
      "recommendations",
      "previous/next links",
      "pagination chrome",
      "login banners",
      "cookie banners",
      "sidebar trending links"
    ],
    "llm_decides_borderline_cases": true
  },
  "html_structure_asserts": {
    "page_required_selectors": ["main", "h1"],
    "field_asserts": {
      "title": {
        "required": true,
        "allowed_tags": ["h1"],
        "forbidden_ancestors": ["nav", "footer", "aside"]
      },
      "body": {
        "required": true,
        "allowed_ancestors": ["main", "article", ".content"],
        "forbidden_ancestors": ["nav", "footer", "aside", ".ad", ".recommend", ".pagination"],
        "min_text_length": 500,
        "max_link_density": 0.3,
        "required_nearby_context": ["h1"]
      }
    }
  },
  "record_asserts": {
    "body_not_empty": true,
    "body_min_chars": 500,
    "title_min_chars": 3,
    "artifact_refs_must_exist": true,
    "render_must_include": ["title", "body"]
  },
  "failure_policy": {
    "on_unknown_route": "freeze_apex_and_request_llm_rewrite",
    "on_structure_assert_fail": "freeze_apex_and_request_llm_rewrite",
    "on_record_assert_fail": "freeze_apex_and_request_llm_rewrite"
  }
}
```

关键点：

- 变化不等于数据；广告、上下篇、推荐、分页等即使变化也可能是噪声；
- LLM 对有用数据做语义判断；
- 判断结果固化到 contract；
- 运行时用强结构 assert 验证页面仍符合 contract。

## 6. 强结构 assert

脚本必须带强 assert。assert 的重点不是字段非空，而是 HTML 结构是否仍然可信。

### 6.1 Route assert

- URL 是否匹配已知 route；
- 该 route 对应的页面类型是否正确；
- 列表页不能被详情页脚本处理；
- 详情页不能被列表页脚本处理；
- 未知路径必须抛出 `UnknownRoute`，不能默默 fallback。

### 6.2 Page-shape assert

> **实现形态更新**：页面结构契约现在由 codec 字面锚点承载——`page_required_selectors` 之类的选择器清单已被明确禁止（生成 prompt 直接禁写，`site_ai/agent_generation.py`）；本节的"像不像目标页型"判断由 `N.codec.html` 的 assert_extract 承担。

判断当前 HTML 是否仍像目标页面类型：

- article detail 必须有主体容器、标题、正文区域；
- list page 必须有重复列表结构；
- search page 必须有搜索结果结构；
- 不应把登录页、错误页、搜索页、列表页误判为详情页。

### 6.3 Field-source assert

判断每个字段来自正确结构：

- 正文必须来自 `main` / `article` / `.content` 等可信容器；
- 不能来自 `nav` / `footer` / `aside` / `.ad` / `.recommend` / `.pagination`；
- 标题应来自合适 heading；
- 图片如果作为正文图片保存，其父容器和附近正文关系必须合理；
- 上下篇链接、相关推荐、广告图不能误判为正文数据。

### 6.4 Record assert

- key fields 不为空；
- 正文长度合理；
- schema 合法；
- artifact 引用存在；
- upsert 幂等；
- 一 URL 可产出 0/1/N 条 record，但必须符合 contract。

### 6.5 Render assert

用系统内 record_view + 脚本模板渲染一次：

- 渲染结果包含核心正文；
- 渲染结果不是空模板；
- artifact 链接可解析；
- 审查页面可读。

### 6.6 失败行为

任何关键 assert 失败：

```text
assert fail
  -> frontier 堵塞该 apex 的 URL
  -> 把一次性 failure evidence 传给 LLM
  -> LLM 重写脚本
  -> 清空 staging 数据
  -> 重新计数 trial
```

failure evidence 不落盘，只在本次 LLM 修复 prompt 中一次性使用。它可以包含 URL、失败 assert、短摘录、DOM 路径、hash、统计指标等，但不能永久保存完整 raw HTML。

## 7. 生成、trial、审查、上线流程

### 7.1 触发生成

当前流程：触发不再是固定 10 个 HTML 样本，而是 apex 计数加权分随尝试升级——`success_count*10 + failure_count*1 > (attempt_count+1)*100`（`site_ai/service.py`、`policy.py`）。下文按写作原样保留其余描述。

LLM 可以：

- 生成完整 apex 脚本包；
- 生成很小的脚本，例如只做 URL 格式去重；
- 继续访问目标网站或数据库补充信息；
- 拒绝生成脚本。

拒绝条件：

> 该站点没有大量模板，也没有“同样的数据结构对应不同 URL”的情况，做脚本收益不高。

拒绝输出应包含理由和建议，例如继续默认抓取。

### 7.2 staging trial

脚本生成后进入 staging。trial URL 不由 LLM 特意挑选，而是由 frontier 自然遇到。

规则：

```text
staging trial:
  frontier 自然遇到该 apex 的 URL
  脚本抓取/抽取/渲染
  所有 route/html/record/render assert 必须成功
  连续成功 10 个 URL 后，进入审查
```

如果任意失败：

```text
失败
  -> frontier 堵塞该 apex 的 URL
  -> 清空本轮 staging 数据
  -> LLM 重写脚本
  -> trial 成功计数归零
```

连续 5 次失败后转人工判断。

### 7.3 staging / production 数据

定义两类数据：

| 类型 | 说明 |
|---|---|
| `staging` | 候选脚本 trial 写入的数据，可随 trial 失败清空 |
| `production` | 已审查上线脚本写入的数据，不因候选脚本失败而清空 |

规则：

- 新脚本 trial 失败：清空 staging；
- 已上线脚本修复 trial 失败：清空 staging，保留 production；
- LLM 若要修改 production，必须在 change plan 中明确说明；
- 审查页面显示是否会修改 production。

建议每轮 trial 有 `staging_run_id`，避免多次重写的数据混在一起。

### 7.4 审查

连续 10 个 URL 全部成功后进入审查。

只审查最后成功版本。例如：

```text
v1 fail
v2 fail
v3 pass 10/10
```

审查主对象是 v3。可以在审查页面简要展示 v1/v2 失败历史，但不需要逐个审查失败版本。

### 7.5 审查方式

默认人工审查。堵塞时可以 LLM 审查。

> **明确远期目标（未实现）**：下述异构双模型交叉审查当前未落地——production_review 只用一个注入的 `review_runner`（`site_ai/production_review.py`）。保留为未来目标。

异构审查原则：

- Codex 生成的脚本，默认先用 Claude Code 审查；
- Claude 生成的脚本，默认先用 Codex 或其他模型审查；
- 审查不了再切换模型或转人工。

审查通过前，该 apex 不进入生产运行。

## 8. 审查页面

审查页面应易读，并展示“由系统内数据渲染出的页面”。

最小展示四块：

### 8.1 渲染预览

调用脚本 `render_url()`，用 record_view + 模板渲染。

这就是用户未来看到的页面。

### 8.2 结构化数据面板

展示：

- record_view 字段；
- 正文；
- 图片、CSS、JS、artifact 引用；
- key fields；
- URL 与 record 的关系；
- 一 URL 是否产出多条 record。

### 8.3 脚本行为摘要

展示：

- 使用哪些全局表；
- 是否使用 URL 表；
- 是否使用 capture / artifact 路径；
- 是否创建自有表；
- 是否保存图片/CSS/JS/小图标；
- 是否会启动自治进程；
- 路由覆盖哪些 path；
- trial 是否 10/10 assert 成功；
- 本次 change plan；
- Git diff 摘要。

### 8.4 人类指令输入框

人可以输入：

- “正文抽得太少”；
- “这个图片应该保存”；
- “这个路径也要支持”；
- “不要把推荐区当正文”；
- “重写脚本”；
- “允许/拒绝保存 CSS/JS”。

提交后由 LLM 修改脚本并重新进入 trial。

## 9. Render / Record 接口

平台按 URL 检索时只知道 apex 和 URL，不一定知道脚本内部表结构。因此脚本必须提供稳定的读/渲染接口。

建议接口：

```python
def get_record_by_url(url: str) -> list[RecordSummary]:
    ...


def render_url(url: str) -> RenderResult:
    ...


def render_record(record_key: str) -> RenderResult:
    ...
```

`RenderResult` 示例：

```json
{
  "html": "...",
  "record_keys": ["..."],
  "record_type": "article",
  "script_version": "...",
  "template_version": "...",
  "warnings": []
}
```

第一版可以直接返回 HTML，最简单。

URL 到 record 的关系由 LLM 在 contract 中声明，允许 0/1/N：

- 详情页通常 1 条 record；
- 列表页可能 0 条 record，但发现很多 URL；
- 搜索页可能产生多个候选 record/link；
- 目录页可能产生目录 record + 多个 chapter link；
- 一个页面也可以产生多条 record。

## 10. Change Plan

LLM 每次生成、重写、迁移、拒绝、上线、修复时，都应输出可读 change plan。审查页面展示它。

示例：

```json
{
  "decision": "generate | rewrite | refuse | migrate | hold_for_human",
  "reason": "...",
  "change_type": "script_fix | site_redesign | new_route | schema_migration | refusal",
  "data_policy": {
    "store_record_view": true,
    "store_body": true,
    "store_artifacts": ["images", "css", "js", "icons"],
    "use_global_url_table": true,
    "use_global_capture_artifact_path": false,
    "use_custom_tables": true
  },
  "migration_policy": {
    "production_data_action": "none | copy | overwrite | migrate | llm_review_needed",
    "recrawl_needed": true
  },
  "assert_policy": {
    "new_asserts": ["..."],
    "failure_freeze_scope": "apex"
  },
  "render_impact": "...",
  "rollback_plan": "..."
}
```

高自由度不通过限制实现，而通过可读 change plan + 审查实现。

## 11. 上线后监控与再审查

上线后主要依靠脚本自带强 assert。

> **已被取代**：里程碑式（100/1000/10000）多次 LLM 审查未采用；实际是单次 finalize 审查——包累计 10 次成功试跑触发（`PRODUCTION_FINALIZE_THRESHOLD`，`site_ai/package_governance.py`），决策词汇 continue/freeze_and_rewrite/request_human_review/update_notes 保留（`production_review.py`）。下面的里程碑设想按写作原样保留。

```text
100 条时 LLM 审查一次
1000 条时再审查一次
10000 条时再审查一次
以此类推
```

LLM 审查输入应是压缩摘要，而不是完整日志：

- 运行总数；
- assert 通过/失败统计；
- 最近 N 条 record_view 样本；
- 最近 N 个 render 预览；
- artifact 存储量；
- 自建表大小；
- UnknownRoute 次数；
- 正文长度分布；
- 重复 record 比率；
- 本地/全局笔记相关片段。

LLM 输出：

```text
continue | freeze_and_rewrite | request_human_review | update_notes
```

如果 UnknownRoute 或关键结构 assert 失败，应立即堵塞该 apex 的 frontier URL，交给 LLM 修复，不等到周期审查。

## 12. frontier 冻结语义

冻结指：

> frontier 堵塞该 apex_domain 的 URL，不继续让该 apex 的 URL 流转到生产脚本。

触发：

- 脚本未批准；
- trial 失败；
- UnknownRoute；
- 强 HTML 结构 assert 失败；
- record assert 失败；
- render assert 失败；
- LLM 审查要求 freeze；
- 连续重写达到 5 次失败后等待人工判断。

冻结期间：

- 该 apex 的 frontier URL 保持 pending/hold；
- 不跑未批准脚本；
- 等 LLM 重写并重新 trial；
- 审查通过后恢复。

主动抓取计划（crawl plans）在冻结时被一并 `paused`，不会绕过冻结语义。

## 13. 主动抓取（已由 crawl plans 取代自治进程）

> **已实现（2026-07-14）**：本节原设计的"自治进程/独立 daemon"被
> `docs/2026-07-13-mainline3-active-crawl-plans-design.md` 的 **registered crawl plans** 取代：
> package 在 `manifest.plans` 声明 0..N 个入口（`plans.py:full` 一次性、`plans.py:incremental` 周期），
> 晋升时注册进 `crawl_plans` 表，由单 scheduler 在固定 round-tail 内按 active id 分批轮转；SQL 用调用方绑定的
> Python UTC cutoff 过滤 `next_run_at`，完整空轮后再查询最早唤醒时间，并在切片预算下执行
> （`BudgetExhausted` 自动续跑）。计划默认可使用平台 `fetch_http` 或 `fetch_playwright`（都返回同一种 `FetchResponse`；`content`/`body` 为 bytes，并提供 `status_code`、`content_type`、`cookies`）；它们自动计切片预算但不自动限速，需要时由脚本显式调用 `reserve_rate_limit(..., cost=...)`（document 意图 cost=10，明确非 document cost=1）。脚本也可以按需选择其他网络方式，但这类流量不由平台自动计费或限速。
> 计划失败从不冻结 apex：连续失败 → `degraded`，作为修复信号进入重写上下文。
> 独立常驻 daemon、容器/网络隔离不再是本设计的一部分。

计划脚本可以（经由平台原语）：

- 自建表（review-gated DDL）并维护自己的游标；
- 自己调用网站搜索页作为入口；
- 通过 `capture_routed_url` 把内容页交回被动链路；
- 自己决定 recrawl 周期（注册 interval）；
- 用普通 Python 写逻辑 assert（如时间降序检查），违反即抛异常。

### 13.1 资源边界

- DDL 由 review stamp 门控（plans.py 与编号脚本均注册为 CrawlerScript；编号脚本另有 10 次试跑门槛，plans.py 以 package approve 作为首次运行前的评审门槛）；
- 每切片预算：`plan_max_fetches` / `plan_max_seconds`；
- 被动 capture 路径默认按发送前 document/other 分类消费进程内 fixed-window cost；主动 `network_gateway` 只自动计切片预算，限速必须由脚本显式 `reserve_rate_limit(..., cost=...)`；裸网络两者都不自动获得；
- 注册时错峰抖动（`now + interval × uniform(0,1)`），百万级同周期计划不会同刻齐发。

## 14. Artifact 与 URL 策略

LLM 可以决定是否保存：

- 图片；
- CSS；
- JS；
- 小图标；
- 字体；
- 其他资源。

如果 LLM 认为这些对渲染完整有价值，可以接受保存。这里不强行节省，因为用户意图是：为了渲染完整，允许保存 CSS/JS/小图标等 artifact。

LLM 也可以决定：

- URL 是否进全局 URL 表；
- 是否只存在脚本自有表；
- 是否做 URL 格式去重；
- 是否什么都不做。

## 15. 拒绝生成脚本

LLM 可以拒绝生成脚本。

明确拒绝条件：

> 网站没有大量模板，也没有同样的数据结构对应不同 URL，做脚本的收益不高。

拒绝输出示例：

```json
{
  "decision": "refuse_generation",
  "reason": "site has low template repetition and no repeated structured data across URLs",
  "recommended_action": "keep_default_capture"
}
```

拒绝不是失败，而是正确决策。

## 16. 外部成熟方案的借鉴点

没有单个外部项目完全满足本方案，但可以组合借鉴：

| 外部方案 | 借鉴点 | 不直接照搬原因 |
|---|---|---|
| Kadoa | schema-first、LLM 判断有用数据、自愈 | 闭源，不能提供本项目要求的自有表/自治进程自由度 |
| Playwright / Cypress / Testing Library | 强 DOM 结构断言范式 | 它们是测试框架，不是抽取系统 |
| Stagehand | selector 使用前验证、漂移检测 | 偏交互动作，不是 record_view 存储 |
| Diffbot / Zyte | 类型化对象抽取产品形态 | 黑盒，不可审查、不可自由建表 |
| Algolia Crawler | `recordExtractor` / `linkExtractor` 接口 | 没有 LLM 语义判断 |
| EXALG / RoadRunner / FiVaTech / DEPTA | 页面结构 fingerprint、模板漂移判断 | 不能判断语义有用性 |
| Pydantic / Pandera / Great Expectations | record_view 质量断言 | 不理解 HTML 来源结构 |

本项目最终采用的是组合方案：

```text
Kadoa 的 schema-first/self-heal 思路
+ Playwright 式 DOM 结构断言
+ Stagehand 式 selector 复用前验证
+ Algolia 式 recordExtractor/linkExtractor 接口
+ EXALG/RoadRunner 式页面结构 fingerprint
+ Pydantic/Pandera 式 record_view 质量断言
```

## 17. 最小实现接口

后续落代码时，建议先钉住四个接口：

1. **`extraction_contract.json`**
   LLM 生成的语义策略、结构 assert、record schema、failure policy。

2. **`manifest.json`**
   apex 文件夹声明：脚本、表、artifact、自治、版本、状态。

3. **`render_url()` / `get_record_by_url()`**
   平台按 URL 检索时调用。

4. **`change_plan.json` / change plan 输出**
   LLM 每次生成/修改/迁移时给审查页面看的意图说明。

这四个定住后，G3 的后续实现可以围绕它们展开。

第一版代码边界：

- `src/webarchiver/site_ai/contracts.py`：manifest、extraction contract、change plan、record/render 接口模型。
- `src/webarchiver/site_ai/site_packages.py`：apex 级站点包物化，写入 `manifest.json`、`contracts/extraction_contract.json`、`change_plan.json`、`router.py`、`render.py`、`assertions.py`。
- `src/webarchiver/site_ai/package_runtime.py`：平台按包内 render entrypoint 调 `get_record_by_url()`、`render_url()`、`render_record()`，不关心脚本内部是否自建表。
- `src/webarchiver/site_ai/runtime_assertions.py`：record/render/route assert 与冻结修复决策。

## 18. 已确定的关键决策摘要

- 脚本接管站点后默认不永久保存 raw HTML；
- 每页保存 `record_view`，正文如果是有效数据必须保存；
- 图片/CSS/JS/小图标等 artifact 是否保存由 LLM 决定，可以为渲染完整而保存；
- 没有脚本的站点继续走默认 raw/capture/artifact；
- apex 是文件夹级治理单位，文件夹下可有多个脚本；
- Git 管理脚本、模板、契约、笔记、审查记录；
- LLM 可写本地笔记和全局笔记；
- 人类可通过网站 UI 改全局 prompt、请求生成脚本、审查时要求重写；
- 生成触发依赖已有 10 个 HTML 样本；
- trial URL 由 frontier 自然遇到，不由 LLM 自选；
- 连续 10 个 URL 全部 assert 成功后才进入审查；
- 任意失败清空 staging，LLM 重写并重新计数；
- 连续 5 次失败转人工；
- 审查通过前不进入生产；
- 上线后 100 / 1000 / 10000 条时 LLM 再审查；
- 主要可靠性来自脚本自带强 HTML 结构 assert；
- UnknownRoute 或结构 assert 失败时堵塞该 apex 的 frontier URL，交给 LLM；
- failure evidence 不落盘，只一次性传给 LLM；
- 资源隔离先做最简单的 PostgreSQL 存储限制和网络限制；
- LLM 可以拒绝生成脚本，尤其当模板重复和多 URL 同 schema 收益不高时。
