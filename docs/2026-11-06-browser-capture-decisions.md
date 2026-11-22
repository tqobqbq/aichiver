# 2026-11-06：浏览器采集与时间回放讨论记录

状态：用户已确认产品方向与下述边界；插件、上传入口及扩展协议尚未实施。本次工作只记录讨论并制定计划，
不把方案建议视为已获确认，不把代码阅读视为浏览器实测。

执行顺序见[执行计划](2026-11-06-browser-capture-execution-plan.md)。现行需求入口为
[需求与框架](requirements-and-framework.md)，实现缺口登记在[当前状态](current-state-and-architecture-debt.md)。

## 1. 已确认的目标与边界

| 项目 | 用户确认的要求 |
|---|---|
| 页面响应采集 | 上传当前页面及其资源的响应正文和项目需要的少量 header 信息，正文未经 DOM 渲染改写 |
| 渲染结果采集 | 上传渲染后的页面内容；不采集截图 |
| 持续采集 | 开启录制后上传网络响应；具体覆盖哪些标签页和协议仍需落实 |
| 登录状态 | 在用户已经登录的浏览器中采集实际取得的内容 |
| 浏览器正文约定 | 接受浏览器已解压、必要时已按字符集解码的响应表示，不要求恢复线上压缩字节 |
| 数据结构 | 尽可能复用现有 URL、Capture、Artifact、Content-Type 结构和写入实现 |
| 回放目标 | 多个请求共同重现网页；不是只提供单条响应查看器 |
| 关联规则 | 沿用现有依照时间选择 Capture 的逻辑，不建立页面与一组 Capture 的固定关联 |
| 不增加的机制 | 不增加页面 Capture 分组、录制会话表、独立网络观察表或全局请求顺序来组织回放 |
| 资源地址 | 沿用现有回放时改写；不在归档时把正文中的资源 URL 改成 Aichiver 地址 |

插件运行期间识别 tab、frame、request，以及保存尚未上传的数据，是采集和传输的工作状态；它们不能被提升成另一套
长期会话、页面资源清单或回放顺序模型。采集时间使用实际获得内容的时间，不以延迟上传时间代替。

## 2. 已核对的当前实现

现有回放主线已经符合“按时间组合多个响应重现网页”的方向：

1. GET 按规范化 URL 查询；POST 还匹配请求 Content-Type 与规范化请求正文。
2. 按目标时间选择最近的 Capture，前后时间均可候选，距离相同时选较早者。
3. HTML、CSS、JavaScript 返回给浏览器前改写资源地址；子请求携带当前选中父 Capture 的时间。
4. 子资源继续按相同规则查找；例如 CSS 中的图片以选中 CSS 的 Capture 时间为参照，不强制全页使用同一个根时间。
5. 注入的运行时代码将 fetch、XHR 等请求转向归档服务。未命中不回源，归档 Artifact 不因回放重写而改变。

| 代码位置 | 已核对的职责 |
|---|---|
| [capture_lookup/selection.py](../src/aichiver/archive/replay/capture_lookup/selection.py) | GET/POST 身份匹配、最近时间选择及正文读取 |
| [api/replay.py](../src/aichiver/api/replay.py) | `/render/{timestamp}/{url}`、正文解码、回放时重写和响应 |
| [rewriter/runtime.py](../src/aichiver/archive/replay/rewriter/runtime.py) | fetch/XHR、动态资源地址与 worker 的归档路由 |
| [archive/writer.py](../src/aichiver/archive/writer.py) | 唯一 CaptureWriter，复用 URL 规范化、Artifact 去重与 Capture 写入 |
| [db/models/captures.py](../src/aichiver/db/models/captures.py) | GET/POST Capture 与 Artifact 模型 |
| [api/archive/routes.py](../src/aichiver/api/archive/routes.py) | 现有保存接口要求服务端执行采集，不能直接用于导入浏览器已经取得的响应 |

当前回放只支持 GET/POST，WebSocket、EventSource 等被运行时代码阻止；不能据此声称已经支持任意网页的全部交互。
这些是协议能力缺口，不要求改变时间关联模型。

## 3. 浏览器响应与现有字段的对应

| 采集内容 | 复用位置或处理方式 |
|---|---|
| URL、GET/POST | 现有 `get_urls` / `post_urls` 身份与 Capture namespace |
| 最终 URL | `final_url_override` |
| HTTP 状态 | `http_status` |
| 响应 Content-Type、实际存储正文的 Content-Encoding | 现有 `content_type_code` 及其内部编码规则 |
| 响应正文 | Artifact；GET 引用 `artifact_id`，POST 引用 `response_artifact_id` |
| POST 请求 Content-Type、正文 | `post_urls.request_content_type_code` 与 `request_artifact_id` |
| 获取完成时间、耗时 | 交给服务端现有 Capture ID 编码和分配逻辑；公开 ID 继续用十进制字符串 |

当前 HTTP transport 使用 `iter_raw()` 保存未解压实体正文；浏览器采集是已确认的不同输入约定。
浏览器提供的内容仍来自响应，不能将“已解压”称为“已经渲染”。处理原则是元数据必须描述实际保存的字节：

- 已解压的正文使用 `content_encoding=None`，不继续声明 gzip/br，也不重新压缩以冒充原响应字节。
- 若接口给出已解码文本，转成 UTF-8 后相应调整 charset；能取得二进制时保留所取得字节。
- 不需要另存全部 header、Cookie、Authorization 或用户的站点凭据来满足现有归档格式。
- DOM 序列化结果属于渲染页面功能，不冒充源响应；与同 URL 源响应如何共同保存和选择，仍是待定设计。

Artifact 去重与 Capture 时间是不同职责。新一次采集即使正文未变，也不能未经决定就用旧 Capture 抹去本次时间；
`if_changed=True` 的现有行为也不能直接充当上传重试去重协议。

## 4. 协议讨论及纠正

206、304、204 等是响应状态码，GET、POST、HEAD、PUT、PATCH 等是请求方法，WebSocket 是连接上的双向消息协议。

| 情况 | 含义与本项目需要处理的事实 |
|---|---|
| 206 Partial Content | 本次响应包含请求资源的一个或多个区间。正文可以完整地包含这些区间；保存与回放需要 Range/Content-Range 等必要信息，不能当作整个文件 |
| 304 Not Modified | 条件 GET/HEAD 的缓存验证结果，本次 HTTP 响应没有正文。浏览器可能使用已有缓存实体；只有验证结果不足以在新浏览器中显示资源 |
| HEAD | 获取对应 GET 的响应元数据，不传输正文；常用于类型、长度、缓存验证与范围能力探测。Content-Length 可描述 GET 的正文长度，不代表 HEAD 传输了正文 |
| 204/205 | 合法的无内容响应，与“插件未能读取正文”不同 |
| 301/302/303/307/308 | 重定向；须明确保留最终响应还是每一跳，以及必要的 Location 信息 |
| PUT/PATCH/DELETE/OPTIONS | 与 GET/POST 仍共享 HTTP 请求/响应形式；方法语义、正文规则与重放条件不同，不需要每个方法一套表 |
| WebSocket | 握手后有双向、有序消息，不能当作若干普通 GET/POST 响应；完整消息回放尚未确定范围 |

此前“只有完整正文才能回放”“一条 Capture 必须是可独立回放的完整资源”的概括已撤回。
无正文响应和区间响应都有正确回放方式。现有 graph 校验的限制是需要评估的实现边界，不能反向成为新产品要求。
“200 空正文”“协议规定无正文”“正文读取失败”必须解释正确，但尚未决定增加新的状态字段；优先利用方法、状态码及现有
Artifact/错误语义，只为实际无法表达的事实提出最小改动。

同样撤回“先建立浏览器观察表，再把完整响应提升为正式 Capture”的默认方案，以及将会话、sequence、固定资源集合视为
整页回放前提的建议。截图、WARC/WACZ、MHTML 容器均未被确认为交付要求。

## 5. 尚待取舍的事项

以下问题不阻碍记录计划和浏览器能力验证；涉及产品行为或 schema 的实现前，应提交具体方案供用户选择。

| 编号 | 待定问题 | 需要给出的依据 |
|---|---|---|
| D1 | 首发浏览器与录制范围 | 建议先 Chromium 桌面扩展；确认当前 tab、导航及子 frame/worker 的范围，Firefox 是否属于首发要求 |
| D2 | 源响应与渲染 HTML 的共同存储和选择 | 同 URL、同时间附近两类正文如何区分；能否只作最小现有字段调整，默认回放显示哪类内容 |
| D3 | 已取得响应的入库入口 | 当前规则要求 package 显式归档；选择窄 package 导入入口，或明确批准浏览器导入的宿主例外。二者都复用 CaptureWriter，不能重新向源站发请求 |
| D4 | 特殊状态与方法的支持范围 | 206/304/HEAD 的实际浏览器数据、所需 header、空正文与缺失语义；是否扩展非 GET/POST。不得默认为已批准统一请求表或每种方法的新表 |
| D5 | 插件接入与上传失败后的处理 | 与现有部署认证、写 Origin 校验衔接；区分新采集、传输重试和提交结果不确定。确认是否允许重复 Capture，避免凭 Artifact 去重承诺请求恰好一次 |
| D6 | 已加载页面的响应采集行为 | 无法可靠追溯全部历史请求；确认附加后重新加载、只保存可读资源及缺失提示。不能为补采自动重发有副作用的请求 |

“尽可能接近现有表”不等于已授权所有新增字段。任何 schema 方案必须说明实际消费者、所保护的语义、不能由现有字段表达的原因，
且不得恢复用户已排除的会话、分组和全局顺序结构。

## 6. 前期多机与外部工具讨论

前期多机讨论保留为背景，尚未选定实施方案：中央控制与 PostgreSQL、按 package 分配执行节点、独立 authoring worker 池
与现有 Cell、Git commit 发布和包持久目录较契合；共享归档存储、远程 drain 和故障接管仍需独立设计。
浏览器插件实施不以多机改造为前提，也不改变现有单 serve 合同。

- [Wayback 官方插件](https://github.com/internetarchive/wayback-machine-webextension/blob/master/webextension/scripts/background.js)
  主要提交 URL 给服务端抓取，不会直接上传用户登录浏览器中的全部响应。
- [ArchiveWeb.page](https://github.com/webrecorder/archiveweb.page) 使用 Chromium 调试协议采集浏览器实际加载的内容，
  是本项目浏览器采集的主要参考；不因此照搬其容器格式、数据库或共享模式。
- [ArchiveTeam Seesaw](https://github.com/ArchiveTeam/seesaw-kit) / [Tracker](https://github.com/ArchiveTeam/universal-tracker)
  展示志愿者领取采集单元、运行脚本并上传的模式；ArchiveTeam 与 Internet Archive 不是同一组织。
- [Brozzler](https://github.com/internetarchive/brozzler) 提供分布式浏览器爬虫与站点行为脚本，可参考执行边界，不要求换用其数据库。

## 7. 文档与实施纪律

平台 schema 由主项目 ORM 与 fresh migration 管理，变更后重建，不兼容旧结构。生成脚本仍不得修改平台定义；保护表名继续从
metadata 与迁移表生成，不增加手写表名清单、SQL 权限拦截或运行时 schema 巡检。
脚本设计偏好只在 `scripts/site_packages/knowledge/script-design-principles.md` 维护；本记录不另建原则来源，
也不把插件实现细节写入 GLOBAL_NOTES。未来真实全流程实验继续按 AGENTS.md 冻结输入和归档证据，不改写旧实验结论。

当前完成的是需求与代码对照、讨论记录和执行计划；浏览器能力、整页重现与上传可靠性均须由后续实测证明。
