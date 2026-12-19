# G2：主题 Frontier

resident coordinator 调度已准入的 GET URL。未处理 URL 按 rank 与 ID 分层首抓，已处理 URL 按 ID 与 urgency 复抓。两条内存队列共用在途状态。调度份额、发现门槛、标注抽样与 sweep 参数来自[当前策略](../config/topic-learning-policy.json)。

## 启动与有界操作

`make local-serve` 同时启动 HTTP API、resident coordinator 和独立 workflow 线程，唯一 AppResources
持有 coordinator leadership 与 PackageRuntime。默认持续调度 frontier/periodic；关闭 `AICHIVER_BACKGROUND_CRAWL_ENABLED`
只停止这两类后台派发，显式抓取请求的到期重试仍由同一 coordinator 推进。第二个同库 serve 不能取得 leadership；
在线 CLI 不另启动调度进程。

服务运行时可在另一个终端执行：

```bash
make local-topic-summary
make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"
```

`seed-topic`、`periodic-run`、`run-topic` 分别调用 `/api/operator/topic/seed`、
`/api/operator/periodic/run`、`/api/operator/topic/run`。
operator 先取得共享 control lock，再在 deadline 内等待已派发工作完成。常驻调度只在派发时持锁，调用执行和
workflow reconcile 不占用这把锁。operator 操作结束后常驻调度继续工作。

frontier/periodic 每次选择或恢复前重新确认专用 PostgreSQL session 仍持 leadership。连接或锁状态不确定时停止新调度，
不凭旧内存状态推进数据库事实。

## 持久事实与恢复

| 表 | 职责 |
|---|---|
| `get_urls` | canonical GET 冷身份，保留完整 path 并用 path_digest 定位 |
| `get_url_states` | 页面 score、页面及最佳来源参照分位、首抓 rank、准入及响应类型、suppression、processing 和 standard-fetch facts |
| `sweep_state` | cursor、sweep_started_at、fixed_tail、threshold_round、urgency_policy_state |
| `apex_domains` | current/pending/waiting、success/failure 和 automatic_authoring_count |

URL identity 与 state 同事务创建。latest GET Capture 按 `(url_id,id)` 推导，不另存 latest pointer。
两个内存队列、在途集合、首抓游标和本轮计数可在重启后重建。首抓定期从最佳 rank 重新扫描，使近期发现的高优先级链接获得机会。复抓只扫描本轮 fixed tail 以内已处理的 URL；cursor 表示安全完成水位，不能跨过仍在排队或执行的复抓项。恢复时复用已提交的轮次，只依据完整轮次的统计调整下轮阈值。

## Package 阶段提交与后续结算

```text
确认 leadership
→ 选择 URL，读取 eligibility、current package 与 processing baseline
→ Runtime 调用 router.select(..., "process_url", {"request": ...})
→ Cell 执行 package，各 SDK 阶段提交并传回完整结果
→ 宿主对携带 page 的结果执行线性 process_page，完成调用清理
→ 调用方独立结算 processing/apex/job facts
→ 更新内存完成前缀并按需写 cursor
```

同 package 的写入口按 FIFO 取得执行位；process_url 至多并行 `router.PROCESS_URL_CONCURRENCY` 个，
periodic/frontend action 独占写执行位，后来的 process_url 不能越过队首独占调用。
render、admission 和 frontend.read 在写 FIFO 之外执行，不占写并发额度；仍遵守路由、取消、drain 与清理规则。
不同 package 可以并行。等待更新、inactive、suppressed 或已失效的 selection 按其当前数据库事实处理；pending package 不作为执行 source。

| 结果 | 调用内事务效果 | Frontier 后续事实 |
|---|---|---|
| completed | 保留已提交阶段 | processing 成功，apex success 增加 |
| skipped | 保留已提交阶段 | processing attempt，success/failure 不增加 |
| deferred | 保留已提交阶段 | 不写 processing attempt，按返回延迟重试 |
| failed | 保留已提交阶段与失败回执 | processing failure，按已有回执结算 apex failure，避免重复计数 |
| 未捕获 package 异常 | 只回滚未完成阶段，已提交阶段保留 | 独立记录 processing failure，apex failure 增加 |
| 取消、timeout、暂不可调用 | 不据失败推断已无效果 | 不增加 success/failure，按调度事实延后或恢复 |

调用内阶段与后续结算之间崩溃时 package 数据可能已存在，主流程结算尚未写入；重试仍可能再次执行 package。
package 持久化应使用站点原生 identity、唯一约束和幂等写法。后续结算的 commit-unknown 只按 URL/sweep 等本业务事实恢复，
不能将 `settlement_failed` 当作 package 已回滚或重新执行的依据。

`suppress/unsuppress` 与 standard-fetch 成功观察按 SDK 阶段提交。默认 hook 只观察 selected canonical GET：
成功写 attempted/success/status 并清 error；失败应写 attempted/error、清 status、保留历史 success。

已确认标准 GET transport failure 必须按调用前 fetch baseline 做 CAS 并独立结算；operation 同时异常时，
processing 与 fetch failure 在同一短事务保存，不能随调用未完成阶段的回滚丢失，也不能覆盖更新的 fetch observation。
默认 hook 已将确认的失败观察随完整 Cell 响应交给宿主；deferred 或超时宽限期收到失败观察时只结算 fetch facts。
同一次调用先成功后失败时，只有其自身已确认提交的成功可以推进 CAS baseline；当前阶段回滚或提交结果未知时仍用
调用前 baseline。详见[持久化决定](persistence-density-decisions.md#113-processingfetch-error-kind)。POST、其他 URL、
自建 client、browser、请求校验失败、quota 失败和后续解析异常不自动冒充这个 transport 观察。

completed/failed 的 apex 计数与自动 authoring 阈值判断共用调用方短事务和 apex 行锁。默认分数为
`5 * success + failure`，阈值为 `50,200,500`；已有 unfinished job 时不重复创建，人工 job 不消耗 automatic count。

## Discovery、Learning 与首抓分层

默认发现把同一页面的链接按 DOM 顺序一次提交。宿主按 canonical URL 去重、按目标 package 批量判断准入，再按来源页是否可信及其参照分位、锚文本或 URL 关键词、可信页之后的免费一跳和随机探索判断主题准入。可信来源的网页优先首抓；资源与附件须分别满足其来源参照分位门槛。新到的父页面可改善最佳分位、准入和队列 rank。收到不同类型的实际响应时重新核对资格。

页面模型使用三个独立的正则逻辑回归，分别学习直接相关、已相关时的强相关概率和链接发现价值。
`value` 是直接相关概率 D。来源可信度、参照分位和 `verify` 都依据 D。强相关概率与发现价值用于人工复核排序。

宿主提交页面观察后，warm-up、value、random、audit 四个渠道共用有界优先队列。定向选择沿用
`0.40 × Fisher 信息量 + 0.35 × 视图分歧 + 0.25 × √D`。稠密和词法视图只提供采样信号。
送标比例随有效直接标签数和权重变化衰减，预热后的定向、随机、审计预算仍为 60%、30%、10%。
派发前核对当前 Capture、学习资格及已有人工标签，写入时再次核对证据和人工优先级。
SDK 提供只读预测与 lineage。模型不可用时网页链接直接准入，复抓调度仍可运行。

### 页面模型的初始权重和续训

同一主题和编码器先恢复学习目录的 `page-model-v5.npz`。首次启动自动读取
[`config/topic-page-model.npz`](../config/topic-page-model.npz)。主题定义或编码器指纹与初始模型不匹配时从策略先验开始。
旧版 `page-model.npz` 不参与加载。模型只持久化数值特征、标签、主域与 Capture 标识和学习状态，不写入原始页面或 URL。
同一 Capture 在最近 4,000 条训练样本内改标时替换旧样本。词表仍按首次持久化结果学习。

初始模型来自 1,628 个近期去重页面、1,241 个主域。旧标注由 LLM 给出，其中 28 个无关标签经定向复看在训练副本中改为弱相关。
1,622 条直接判断里有 86 个相关页，其中 11 个强相关。1,601 条发现判断里有 78 个有用入口。
按主域隔离的五折预测中，直接相关、强相关、发现价值的 AP 分别为 0.8583、0.3842、0.8658。
在 0.5 复核阈值下命中 71 个、漏报 15 个、误报 11 个。历史主动选样和有限复看会影响这些数字，不能据此推断整网准确率。

重新训练时准备按时间排序、正文去重的 JSONL 或 JSONL.gz，每行包含
`capture_id`、`apex_key`、`readable_text`、`label_text`、`template_noise_ratio`、`direct`、`discovery`。
使用当前主题配置和编码器即可离线训练，不连接数据库，也不向外部模型发送请求。

```bash
PYTHONPATH=src OPENBLAS_NUM_THREADS=1 python3 scripts/train_page_model.py \
  work/training.jsonl.gz work/topic-page-model.npz --reference config/topic-reference-sample.npz
```

具体参数、持久化边界与模型行为见[运行合同](site-ai-package-runtime-contract.md#urldiscoverylearning-与-frontier)。

## HTTP quota 与验证

标准 `http.get/post` 在 transport 前由宿主预约一次 canonical apex quota：
数据库时钟、apex advisory transaction lock 和窗口原子更新定义准入。每次显式请求只预约一次，redirect 不另计 cost。
该短事务独立于 package 业务事务，回滚不退回已预约额度；quota 不确定时不开始 transport。

宿主共享 HTTP/TLS 连接池，cookie 每调用隔离；timeout 使用显式/默认值与剩余 deadline 的较小值，browser 导航也受 deadline
约束。这些 helper 规则不限制可信 package 直接使用网络库。

验证覆盖两条队列的交错派发、并发完成的安全水位、固定 tail 与重启、阶段提交与后续结算之间的崩溃窗口、准入分位与标注抽样。旧版 fast-feedback 数据和 Gate 记录按各自实验时的设计解释。
