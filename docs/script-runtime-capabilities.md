# Site-AI Runtime Capabilities

Fresh package没有持久capability grant、manifest allowlist或`ScriptBase` capability report。固定平台契约只有
`router.run`、`lifecycle.prepare/trial`和`LIMITS`。

## Package 可用能力

三个入口都可以：

- 通过`ctx.db`操作任意项目表；
- 使用`ctx.http`/`ctx.browser`平台helper；
- 显式`submit_url`、`store_artifact`或保存archive capture；
- 自建requests/httpx等client；
- 使用raw socket；
- 启动子进程；
- 读写当前invocation scratch。

平台不要求package事先声明这些能力，也不通过AST禁止直接网络或subprocess。人工审核应查看真实diff、
effective limits和validation结果，而不是依赖声明式capability list。

## 平台 helper 的保证

helper可以提供URL安全检查、HTTP/Playwright封装、apex fixed-window rate limit和更细的request boundary。
这些保证只覆盖helper调用。直接网络不会自动经过helper policy，也不会自动消费apex counter，只可靠受到
invocation总wall/memory/PID等资源边界约束。

普通helper fetch默认零内容持久化。持久URL、Artifact和archive capture必须由package显式调用对应接口。

## 不可获得的项目能力

package不能得到项目DSN、SQLAlchemy Session/engine、原生connection/cursor、bare Git、candidate、其他
package source或宿主凭据。`ctx.db` broker拒绝transaction/session/role/cluster/server-file管理命令。

这些限制保护transaction和发布来源，不提供package间表隔离或防数据外传；任意表读取加任意网络决定了
package属于trusted-code模型。

## 可选算法/旧构件

仓库中的browser escalation、template-tree codec或非Site-AI脚本capability helper可以继续服务其明确
调用方，但不能成为fresh package发布门，也不能恢复编号script、manifest或旧runtime mode状态。
