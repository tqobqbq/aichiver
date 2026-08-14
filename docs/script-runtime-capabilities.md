# Site-AI Runtime Capabilities

Fresh package没有持久capability grant、manifest allowlist或`ScriptBase` capability report。固定平台契约只有
`router.run`、`lifecycle.prepare/trial`和`LIMITS`。

## Package 可用能力

三个入口都可以：

- 通过`ctx.db`操作任意项目表；
- 使用`ctx.http`/`ctx.browser`平台helper，或显式调用`ctx.archive_capture`联网；
- 显式`submit_url`、`store_artifact`或保存archive capture；
- 启动子进程；
- 读写当前invocation scratch。

平台不要求package事先声明这些能力，也不通过AST禁止subprocess或网络库 import。运行时把 package及其
子进程放入无宿主/公网egress的独立network namespace；普通INET socket无route，raw socket因零capability
不可用，subprocess继承同一边界。
人工审核应查看真实diff、effective limits和validation结果，而不是依赖声明式capability list。

## 平台 helper 的保证

helper提供URL安全检查、HTTP/Playwright封装、apex fixed-window rate limit和更细的request boundary，
并由宿主worker执行实际联网。宿主transport可配置`direct`、`pool:auto`或opaque route；`direct`不是
package直连，runtime child不获得route坐标或逐调用选择接口。

计划调用中，宿主在dispatch四种network/archive helper前预扣`max_fetches`，并以monotonic deadline强制
`max_seconds`。候选捕获耗尽异常不能清除host-only exhaustion状态或把本轮伪装成普通成功。

普通helper fetch默认零内容持久化。持久URL、Artifact和archive capture必须由package显式调用对应接口。

## 不可获得的项目能力

package不能得到项目DSN、SQLAlchemy Session/engine、原生connection/cursor、bare Git、candidate、其他
package source或宿主凭据。`ctx.db` broker拒绝transaction/session/role/cluster/server-file管理命令。

这些限制保护transaction、发布来源和直接网络边界，不提供package间表隔离或完整防数据外传；package
仍可把任意表数据放入获准的公网helper请求，因此属于trusted-code模型。

## 可选算法/旧构件

仓库中的browser escalation、template-tree codec或非Site-AI脚本capability helper可以继续服务其明确
调用方，但不能成为fresh package发布门，也不能恢复编号script、manifest或旧runtime mode状态。
