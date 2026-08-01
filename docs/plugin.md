# 浏览器扩展边界

浏览器扩展已经删除，不是当前产品运行面或一期承诺。`extension/`、human handoff 路由和相关 token 设置均不存在；`routes_plugin.py` 只报告能力状态，不提供 browser ingest。

当前稳定事实：

- `stable_capabilities=[]`
- `browser_ingest_supported=false`
- 没有单页提交、时间窗口采集、离线缓冲、session import 或 handoff queue
- 反爬升级失败以 `blocked` 收尾，不等待浏览器扩展人工回写

如果未来重新提出扩展采集，必须作为新需求单独定义并审核：

- 上传数据格式、大小和幂等身份
- 域名 allowlist、登录材料作用域和加密
- token 签发、过期、吊销和审计
- 离线队列的保留、重试和冲突语义
- 扩展与 capture/artifact 的事务边界

在这些问题被明确批准前，不创建占位扩展目录、兼容 API 或安全承诺。需要 JavaScript 页面时，当前主线使用受治理脚本的 Playwright/browser provider，而不是浏览器扩展。
