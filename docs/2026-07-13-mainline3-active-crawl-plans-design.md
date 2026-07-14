# 主线三 v2:控制反转 + 主动爬取计划(active crawl plans)

日期:2026-07-13。状态:已实现(2026-07-14,P1–P5 全部落地;偏差与落点见 §11 实现备注)。
前置:docs/script-runtime.md、docs/script-authoring.md、2026-07-10 GET/POST split + sweep 设计。

## 0. 一句话

平台从"规定流程的框架"变成"提供原语的库 + 安全内核":脚本用平台原语自由组合自己的爬取逻辑;
新增**主动入口**——LLM 为站点生成全量/增量计划,按各自周期被调度进内存执行,不依赖主 url 表和友链。

## 1. 用户已拍板的决策(不再讨论)

| # | 决策 |
|---|---|
| D1 | 双入口并存:被动(URL→router.py→N.py,保持现状)+ 主动(调度器到期直接调包内入口函数) |
| D2 | 持久化控制反转,**硬切换**:删除 CapturePipeline 固定流程 / SaveResult / storage_kind;脚本显式调用原语 |
| D3 | **无证据自动记录**。平台对一次运行只知道"正常返回=成功,抛异常=失败";返回值自由,平台不解析 |
| D4 | 主动模式存自建表,内容页**不建 get_urls 行**,不参与 sweep 复扫;被动外部调度仍可用 |
| D5 | 礼貌限速下沉到 fetch 咽喉点;脚本无裸网络 |
| D6 | 调度 = crawl_plans 表到期索引 + 自适应睡眠轮询;运行按**切片预算 + 自动续跑** |
| D7 | 逻辑 assert = 脚本里的普通 Python 代码(LLM 探索得出),平台零机制;失败不 freeze_apex |
| D8 | 规模目标 10^5~10^6 个域名计划:模块缓存加 LRU 上界,包目录路径收口备分片 |

## 2. 原语(script_api 扩展后的全集)

脚本产生外部效果的唯一途径。全部经 `current_runtime()` 绑定,plans.py 的自由函数与 N.py 方法同样可用。

```
fetch(url, *, method="GET", body=None, ...) -> FetchResult   # 唯一网络出口;内含限速+预算
store_capture(fetch_result, ...) -> capture_id               # 平台捕获行+artifact;顺手更新回放 urlkey 索引
store_artifact(data, content_type) -> artifact_id            # 已有
table_ensure(name, columns)                                  # 已有(ensure_custom_table)
table_insert(name, rows)                                     # 已有(write_custom_rows)
table_select(name, where=..., limit=...) -> rows             # 新增
table_update(name, values, where=...)                        # 新增
table_delete(name, where=...)                                # 新增
capture_routed_url(url, **kw) -> 脚本自由返回值               # 已有;经限速可重入闸
render_routed_url(url)                                       # 已有
submit_url(url) / submit_urls(...)                           # 已有;主动脚本可选择性投喂主 frontier
lookup_url(url) -> UrlState | None                           # 已有
standard_capture(url) -> capture_id                          # 便捷函数 = fetch+store_capture+发现链接
```

- 自定义表 CRUD 的 where/values 走**参数化白名单**(列名校验 + 绑定参数),不接受脚本拼 SQL 串。
- 授权链不变:trial 沙箱无条件,生产 DDL 仍走 10 次试跑 + 评审 + 环境开关。
- 逻辑 assert 无原语:`assert 时间有序`、`if 标题不一致: raise` 就是普通代码(D7)。

## 3. 删除项与消费者迁移(D2/D3)

删除:`SaveResult`、`storage_kind`(2 基类 + site_ai/execution.py + 3 个测试文件)、
CapturePipeline 的固定 fetch→save_data→discover_urls 时序、`execute_with_script` 对返回
dict(capture_kind/capture_id)的强制校验。

原则:**契约只存在于平台组件之间,不跨脚本边界。**脚本边界只剩异常语义。

| 今天靠脚本返回值 | 去向 |
|---|---|
| run_selected 判成败(status/escalation) | 异常与否;challenge/blocked 由 fetch 内部升级结果直接落平台状态 |
| 回放 urlkey 索引更新(capture_kind/id) | 移进 store_capture 原语(数据出生地) |
| 奖励模型特征(page_topic_score 等) | 留在被动 sweep 路径,由 standard_capture 内部计算;主动路径不喂奖励模型 |
| site_ai record 持久化(record_view) | ScriptBase 默认 capture_url 内部完成(见 §4),不再经返回值转运 |
| record_trial 的 validation_report | 由试跑 harness 平台侧生成(成功/异常 + codec assert 结果) |

## 4. ScriptBase 的去留

保留,但降级为**便捷层而非契约层**:`ScriptBase.capture_url` 的默认实现就是
`standard_capture`(内含 codec assert_extract + record 持久化 + 链接发现),简单被动站点的 N.py
仍然五行写完;任何脚本可整体覆写,平台不假设覆写后做了什么。
路由、注册(crawler_scripts 表)、AST 合同校验(必须导出 receive_url/capture_url/render_url/render_capture)全部不变。

## 5. 主动计划:plans.py + crawl_plans 表(D1/D6)

### 包内形态

`scripts/site_packages/<id>/plans.py`(顶替删除的 autonomous_daemon.py 存根),LLM 生成,
导出自由函数,如 `full(ctx)` / `incremental(ctx)`。plans.py 与 N.py 一样注册进 crawler_scripts,
运行时以其 script_id 绑定,自定义表授权沿用现有链。计划自己的游标/水位线存**自己的自定义表**。

manifest 新增节(materialize/promote 时同步到 DB):

```json
"plans": [
  {"entry": "plans.py:full",        "interval_seconds": null},
  {"entry": "plans.py:incremental", "interval_seconds": 86400}
]
```

### crawl_plans 表(仿 SweepState 的小状态表风格)

```sql
CREATE TABLE crawl_plans (
    id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    route_script_id      BIGINT      NOT NULL,          -- site_packages/<id>
    entrypoint           VARCHAR(200) NOT NULL,          -- "plans.py:incremental"
    interval_seconds     BIGINT,                         -- NULL = 一次性(全量)
    status               VARCHAR(20) NOT NULL DEFAULT 'active',  -- active|paused|degraded|done
    next_run_at          TIMESTAMPTZ NOT NULL,           -- 注册时加抖动错峰
    last_run_at          TIMESTAMPTZ,
    consecutive_failures INT         NOT NULL DEFAULT 0,
    last_error           VARCHAR(500),
    UNIQUE (route_script_id, entrypoint)
);
CREATE INDEX ix_crawl_plans_due ON crawl_plans (status, next_run_at);
```

### 调度循环

到期查询:`WHERE status='active' AND next_run_at <= now() ORDER BY next_run_at LIMIT k`。
内存 O(到期批),百万行靠索引;沿用"单爬取进程单库"契约,不加行锁。

挂载点 = CrawlPool.crawl 主循环:sweep 派发之余,若有到期计划且计划槽有空
(`plan_workers`,默认 1,防止计划饿死 sweep),向同一线程池提交一个计划切片;
`queue_exhausted` 判定改为"sweep 空 且 无到期计划 且 无在飞计划"。
`--workers 0` 单线程路径:sweep 空闲的迭代里内联跑一个到期切片。
另加 `webarchiver plan-run [--due|--plan-id N]` 手动/外部 cron 兜底。

### 切片与续跑(D6)

- 每次调用给预算(`plan_max_fetches`/`plan_max_seconds`,settings);fetch 内计数,超限抛 `BudgetExhausted`。
- 脚本契约只有一条:**边跑边把游标写进自己的表,让 BudgetExhausted 直接飞出去。**
- 调度器结算:
  - 正常返回 → 一次性计划 `status='done'`;周期计划 `next_run_at = now + interval + jitter`,failures 清零
  - `BudgetExhausted` → 不算失败,`next_run_at = now`(下个 tick 续跑)
  - 其他异常 → `consecutive_failures += 1`,`last_error` 截断存,`next_run_at` 照常后滚;
    达阈值(`plan_degraded_after`,默认 5)→ `status='degraded'`(= 修复信号,LLM 重写流程消费它);
    **永不 freeze_apex,内容归档照常**(D7)
- 会话事务:正常返回与 BudgetExhausted 提交;其他异常回滚(游标同滚,重跑幂等)。

## 6. 礼貌下沉与可重入(D5)

`ApexThrottle` 移出 CrawlPool 私有,成为进程级单例(application/politeness.py),两处共用:

1. **CrawlPool 派发预过滤**:保留现有 try_acquire/deferred 机制(避免 worker 停车睡觉)。
2. **fetch 原语内强制**:所有网络发送前必经。

可重入修改:`_in_flight: set[int]` → `dict[apex_id, owner_token]`;token = 根 ScriptRuntime 标识
(随 child() 继承)。规则:

- 同 token 对同 apex 的嵌套 fetch(搜索页→内容页同域):跳过串行闸,**仍阻塞等最小间隔**再发。
- 异 token:阻塞等待(计划切片场景)或走池预过滤(sweep 场景)。
- 修复现存漏洞:`gateway.dispatch_capture` 嵌套调用今天完全绕过限速,下沉后自动收口。

脚本无裸网络:生成侧 lease 校验禁 import requests/httpx/socket(现有 AST 校验扩一条名单)。

## 7. 规模加固(D8)

- `loader._MODULE_CACHE` 加 LRU 上界(默认 4096 模块);逐出安全——运行中的帧持有模块引用,
  Python GC 保证不被拔地毯,逐出只是允许回收。
- 包目录路径构造收口到单函数 `package_dir_for(script_id)`(package_paths.py);当前平铺不变,
  未来分片(`site_packages/<id%1000>/<id>/`)= 改一个函数 + 一个搬迁脚本,本期不做。
- 注册 10^6 个"每天一次"必须错峰:next_run_at = 注册时刻 + interval × uniform(0,1)。

## 8. 生成侧接线(site_ai)

- WRITE 提示词追加:可选生成 plans.py;效率捷径必须由脚本内持续验证的逻辑 assert 背书
  (例:增量只看第一页 ⇐ 每次运行验证结果按时间降序;失败则本次降级深翻页并抛异常让计划记失败)。
- materialize/promote:解析 manifest.plans → upsert crawl_plans 行(带抖动);包冻结/重写时 pause 其计划。
- `status='degraded'` 是唯一修复信号载体:重写流程按它选站,重写通过后复位 active。

## 9. 实施阶段(TDD,每阶段绿灯)

| 阶段 | 内容 |
|---|---|
| P1 | 原语补全(table CRUD 参数化)+ 删 SaveResult/storage_kind + 异常语义接线(execute_with_script/run_selected/site_ai)+ standard_capture 默认实现 |
| P2 | ApexThrottle 单例化 + owner-token 可重入 + fetch 咽喉点强制 + gateway 绕过修复 |
| P3 | crawl_plans 表 + 调度 tick(CrawlPool/单线程/plan-run CLI)+ BudgetExhausted 切片续跑 |
| P4 | manifest.plans → 注册/晋升/冻结接线 + WRITE 提示词 + degraded 修复信号消费 |
| P5 | 模块 LRU + package_dir_for 收口 + 错峰抖动 |

## 10. 非目标

- 不做证据/台账/record_check(D3);不做每计划独立 daemon 进程;不做 OS cron 依赖(仅兜底);
- 主动路径不喂奖励模型、不进 get_urls/sweep(D4);目录分片本期不实施(仅收口)。

## 11. 实现备注(2026-07-14)

落点与设计的少量偏差:

- 自存储爬虫的声明从结果 magic key(`_site_ai_storage_kind`)改为 codec 合约字段
  `record_identity.url_to_record_cardinality == "none"`,平台以 render-back 验收。
- 遗留 dict 返回(带 `capture_id`)在 worker/execute 侧保留为 fallback 通道,
  外部撰写、从不调用存储原语的模块继续可用;平台自己的判定只看 RecordedCapture。
- `package_dir_for` 收口落在最低层 `paths.py`(`site_package_dir_in`/`site_packages_root_in`),
  routing/worker/bootstrap/agent_targets/site_ai.package_paths 全部经由它;未来分片只改这两个函数。
- 模块缓存 LRU 上限为 `settings.script_module_cache_entries`(默认 4096),
  淘汰同时弹出 `sys.modules`,内存可真正回收。
- crawl_plans 注册发生在晋升(approve)时而非物化时:staging 试跑永远不会排程。
