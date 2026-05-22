# ReplayWeb.page

## 基本信息

- 类型：开源 web archive replay / WACZ replay 工具
- 主线归属：主线 1
- GitHub：<https://github.com/webrecorder/replayweb.page>
- 官方网站：<https://replayweb.page/>
- GitHub stars：945（截至 2026-05-17，通过 GitHub API 查询）
- 最近活跃：`2026-04-29T21:37:40Z` pushed_at（截至 2026-05-17，通过 GitHub API 查询）

## 公开资料里的实现框架细节

- 核心定位是 serverless browser replay：浏览器直接加载归档包并在本地完成 replay，而不是必须依赖一个长期运行的 replay server。
- 项目围绕 Webrecorder 生态中的 WARC / WACZ / web archive replay 工作，重点是让归档包可移植、可嵌入、可直接打开。
- replay runtime 使用 service worker 拦截页面资源请求，把 replay 环境和真实网络访问隔离开。
- WACZ 是核心输入格式之一，适合把归档内容、索引和元数据打包成一个可分发单元。
- 公开说明强调 on-demand loading：大归档不需要一次性全部下载到浏览器，可以按 replay 请求加载所需记录。
- ReplayWeb.page 可以作为独立 Web 应用使用，也可以嵌入到其他页面或应用里作为 replay 组件。

## 与 WebArchiver 的相同点

- 都关心“保存后的网页如何被可信地重新打开”，而不是只存原始文件。
- 都需要把归档证据、索引、重写和展示层分开。
- 都会面对现代网页里的动态资源、跨资源依赖、URL rewrite 和 offline replay 问题。
- 都适合把 WACZ 视为归档交换包，而不是把它当作唯一内部数据库模型。

## 与 WebArchiver 的关键差异

- ReplayWeb.page 是 replay runtime，不负责采集调度、AI 生成脚本、topic frontier 或结构化保存治理。
- ReplayWeb.page 的主接口是归档包 replay；WebArchiver 当前的主接口仍是 `capture_id`、artifact manifest 和 `render_view(capture_id)`。
- ReplayWeb.page 偏向 client-side replay；WebArchiver 还需要 operator API、数据库 lineage、search index、script-owned table 和长期学习事件。

## 对本项目的启发

- WebArchiver 的 replay/export 层应继续保持“内部 capture lineage”和“外部 WACZ package”分离：内部用 `capture_id` 管理证据，导出时再生成 WACZ。
- `render_view(capture_id)` 后续可以抽出更明确的 replay adapter：同一 capture 既能走内部 render，也能导出/委托给 WACZ-compatible replay。
- artifact manifest 应逐步补足 resource index、dependency index 和 content-type rewrite hints，让浏览器 replay 不必依赖临时拼接。
- 当前 `/api/replay/{capture_kind}/{capture_id}/resource` 已复用 `decide_replay_rewrite()` 做 content-type-aware replay dispatch；缺失 content type 时会对 HTML-like decoded text 做保守重写，避免 route 层重复维护 HTML/CSS/pass-through 判断。
- 当前 `/api/replay/{capture_kind}/{capture_id}/resource?url=...` 已把 on-demand resource loading 思路落到父 capture 作用域：committed resource capture 仍优先；缺失 committed capture 时，route 会只读回退同 URL 且 `source_capture_kind/source_capture_id` 精确匹配父 capture 的 `PendingNetworkResponse`，不设置 `used_at`，HTML/CSS pending body 仍走 `decide_replay_rewrite()` 与 replay rewrite helpers。
- 当前 `GET /api/replay/{capture_kind}/{capture_id}/readiness-profile` 会输出 `replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1`，把 on-demand resource、dependency index、rewrite decision、URI-M headers 和 WARC/WACZ export status 汇总成 compact readiness profile；它不返回 raw URL、dependency URL、payload bytes 或 artifact paths，并用 `not_full_browser_replay` / `artifact_paths_not_returned` 说明这不是 ReplayWeb.page service worker runtime。
- service worker replay 说明 replay isolation 可以放到浏览器侧完成；这为 WebArchiver 后续增加 embedded replay viewer 提供了方向。
- on-demand loading 对大规模归档很关键：WebArchiver 不应要求导出包或浏览器一次性载入全部 artifact。

## 建议优先借鉴

1. 把 WACZ 作为 export / interchange package，而不是替代内部 `capture_id` 模型。
2. 为 replay export 补 resource index、dependency index 和 rewrite hints。
3. 在 `render_view` 之外规划一个 embedded replay adapter，后续可接入 service worker replay。
4. 支持 on-demand resource loading，避免大归档 replay 必须全量下载。

## 参考资料

- <https://github.com/webrecorder/replayweb.page>
- <https://replayweb.page/>
- <https://replayweb.page/docs/>
