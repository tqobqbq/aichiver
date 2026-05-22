# Zyte API

## 基本信息

- 类型：成熟商业网页提取/浏览器抓取 API
- 主线归属：主线 3，兼顾主线 2
- 官方文档：<https://docs.zyte.com/zyte-api/>

## 为什么纳入

- Zyte 是长期做网页抓取基础设施的公司。
- 它公开资料里最值得借的不是“模型多强”，而是“把抓取能力产品化成受限且清晰的能力面”。

## 公开资料里的实现框架细节

- 官方产品长期围绕这几类能力：
  - browser rendering
  - actions / interaction
  - automatic extraction
  - anti-ban / proxy / delivery reliability
- 也就是把“网页抓取”拆成：
  - 访问网页
  - 必要时渲染
  - 必要时执行动作
  - 返回结构化抽取结果
- 这不是让用户上传一段任意抓取代码，而是通过受控 API surface 组合能力。

## 与 WebArchiver 的相同点

- 都想只取真正有价值的信息，而不是整站无差别存一遍模板。
- 都要处理 browser interaction 和 structured extraction。
- 都要面向复杂站点和反爬环境。

## 与 WebArchiver 的关键差异

- Zyte API 是黑盒托管服务，WebArchiver 是自建平台。
- Zyte API 不关心你的 artifact/replay/route governance。
- WebArchiver 还需要把原始证据长期保存下来，而不仅是返回提取结果。

## 对本项目的启发

- 主线 3 最重要的不是“让 AI 随便写代码”，而是把平台允许的抓取能力集合做清楚：
  - render
  - platform proxy / proxy_fetch
  - click
  - wait
  - login bootstrap
  - extract text
  - extract structured fields
  - collect links
- 这与当前 `capability_policy` 的方向一致，但还可以继续做细。
- 未来 generated site spec 应优先声明 capability 组合，而不是直接给 Python AST。
- 本轮把 Zyte 式受控访问能力映射为 runtime capability：`proxy_fetch` 表示“通过平台代理访问”，它可在 requests-only runtime 中被声明和审核，但不把代理 URL、凭据或反封锁细节交给生成脚本。

## 建议优先借鉴

1. capability-oriented API surface。
2. 自动提取与浏览器动作的分层。
3. 让“站点特化”建立在受限能力集上。
4. 将 platform proxy 明确建模为 capability，而不是脚本内自由配置。

## 本轮映射到 WebArchiver 的改动

- `RuntimeCapability` 新增 `proxy_fetch`，requests-only / selective-render / browser-first runtime 都可审核该能力。
- `GeneratedSpecV1` 的 `action_plan` 和 `capability_policy` 可声明 `proxy_fetch`。
- `proxy_fetch` 编译到 legacy generated script plan 时仍映射到受控 `http_get` transport，表示代理由平台 runtime 或 API 请求参数提供。
- 文档将 `proxy_fetch` 记录为 platform proxy capability，避免生成脚本直接持有代理凭据。

## 参考资料

- <https://docs.zyte.com/zyte-api/>
- <https://www.zyte.com/zyte-api/>
