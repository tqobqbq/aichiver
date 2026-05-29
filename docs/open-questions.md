# 待确认问题

以下问题仍值得在后续实现前确认，它们会直接影响实现顺序或接口边界：

- ~~身份与工作区模型是要尽快补齐 ORM 与 API，还是暂时继续以迁移存在为主、产品面延后？~~ 已决策：移除身份与工作区模型，项目不需要多用户多工作区
- ~~历史 `script_routes` 方向是保留为兼容桥接，还是明确退休？~~ 已决策：明确退休，route package selection 作为治理主路径；没有治理选择时使用已注册 requests baseline，顶层 `scripts/router.py` 已删除
- ~~`sites`、`sessions`、`search` 这些轻量挂载面在近阶段要补成真实产品面，还是继续保持占位？~~ 已决策：`search` 保留并连接真实查询服务；`sites`、`sessions` 空占位 API 先删除，待真实产品面再引入
- ~~route package 的 package manifest 是否要尽快显式化，而不是继续主要依赖 hook 约定？~~ 已决策：先采用轻量 `scripts/<folder_id>/manifest.json` 元数据契约，只声明 package kind、folder id、`router.py` entrypoint 和 `route_url` capability；暂不引入完整 reviewed route-rule 对象
- ~~operator bootstrap 是否需要正式 CLI 或挂载 API，而不是只存在内部 service 能力？~~ 已决策：先提供 `python3 -m webarchiver.main bootstrap` CLI
- ~~object storage 生命周期、版本化和清理策略要在什么阶段纳入正式运维面？~~ 已决策：项目内先提供 `python3 -m webarchiver.main storage-audit` 做手动 orphan artifact 审计和显式 `--delete` 清理；S3 bucket versioning、object lifecycle policy 和长期归档分层保留为对象存储侧运维策略。

## 本轮文档审查产生的新问题

- ~~`CrawlFrontier` ORM 模型缺失~~：已决策，`urls` 表承载调度状态，不恢复独立表
- ~~`shared_storage.py` 的 `workspace_id` 引用~~：旧版 `scripts/system/shared_storage.py` 已删除
- ~~`DomainRoutePackage` 状态值命名~~：已决策并落地，代码已引入 `validated` 和 `rolled_back`
- ~~`search/service.py` 引用不存在的 `error_message` 列~~：已修复，搜索改用实际存在的 capture / URL 状态字段
- ~~`/api/router` 与 `POST /api/router/register` 端点~~：已移除；路由治理统一走 `route-packages` API
- ~~`persistence.py`、`config.py` 等空/别名模块~~：已清理删除

## 2026-05-16 外部项目对照后已确认的问题

- ~~下一阶段优先做 Frontier 调度成熟化，还是先做 AI Generated Spec v1？~~ 已决策：先做 Frontier 调度成熟化。Frontier 是网页保存质量、主题学习闭环和 AI 脚本效果评估的共同基础。
- ~~“只保存有用信息”是否仍应默认保留完整原始证据？~~ 已决策：不是。默认只保存一份主 payload，数据库只保留 `payload_storage_key`、hash、size、类型、状态、评分和调度等最小元数据；AI 生成脚本如果替换原始 response body，也必须把结果序列化为外置 payload 对象，不把 `structured JSON` 作为主内容内联进数据库。
- ~~运行中学习是否必须全部经过 `new spec -> trial -> review -> promote`？~~ 已决策：不必须。低风险调度学习和 scorer 参数可以自动生效，但必须保留未审查记录；后续可以追加审查。已审查记录也必须保留，并允许再次审查。
