# ArchiveWeb.page

## 基本信息

- 类型：开源浏览器内网页归档工具
- 主线归属：主线 1
- GitHub：<https://github.com/webrecorder/archiveweb.page>
- 官方网站：<https://archiveweb.page/>
- GitHub stars：1,472（截至 2026-05-16）
- 最近活跃：`2026-04-30T08:27:33Z`

## 公开资料里的实现框架细节

- 核心形态是浏览器内人工交互归档，而不是后台自动 crawler。
- 用户在真实浏览器上下文中访问页面、登录、点击、展开内容，再保存归档。
- 输出对齐 Webrecorder 生态，重点是可回放、可移植的 WACZ。
- 保存过程把浏览器会话、访问顺序和交互后的页面状态作为归档上下文的一部分。
- capture 和 replay 仍然分离：采集时的浏览器交互不是唯一访问方式，保存后的包可以由回放工具解释。

## 与 WebArchiver 的相同点

- 都关心浏览器时代网页的可保存性，而不是只下载静态 HTML。
- 都需要在“原始证据”和“可展示回放”之间保留清楚边界。
- 都会遇到登录态、人工筛选、动态展开、分页等自动化不稳定场景。

## 与 WebArchiver 的关键差异

- ArchiveWeb.page 更偏人工保存和浏览器插件/应用体验。
- WebArchiver 的目标还包括 topic frontier、AI 站点特化脚本、结构化表和持续学习。
- ArchiveWeb.page 不解决搜索引擎式调度，也不提供 AI generated route package governance。

## 对本项目的启发

- 浏览器交互不应只作为失败 fallback，也可以是一种受控 capture capability。
- AI 生成脚本需要能声明“需要浏览器交互 / 人工介入 / 已有 session context”，而不是把这类场景都归成脚本失败。
- WACZ 适合作为可移植交换包，但不应取代 WebArchiver 内部 `capture_id` 驱动的 render contract。
- browser session、credential use、manual intervention 应记录为可审查事件。
- 对高价值页面，脚本可选择保存完整浏览器证据包；对模板噪声页面，脚本仍可只保存结构化记录和必要证明材料。

## 建议优先借鉴

1. 把 manual/browser-assisted capture 作为正式 capability。
2. 在 generated workflow 中记录浏览器会话和人工介入证据。
3. 把 WACZ export 放在 artifact/export 层，而不是替换内部保存模型。
4. 为登录态和交互态保存补更明确的审计字段。

## 参考资料

- <https://archiveweb.page/>
- <https://github.com/webrecorder/archiveweb.page>
- <https://webrecorder.net/>
