# Package 执行边界核对矩阵

package 是完全可信的应用代码。每 package 的常驻 Cell、调用 token 和宿主 RunScope 提供执行及资源生命周期边界，
不是权限边界。本矩阵同步[常驻 Cell 运行时](2026-10-07-resident-cell-runtime-design.md) 的确认合同；列出应验证的事实，
不表示测试已通过。
详细合同见 [Package Runtime 合同](site-ai-package-runtime-contract.md)。

| 边界 | 设计合同 | 应验证的事实 |
|---|---|---|
| 应用所有权 | 单 worker serve 的一个 AppResources 和一个 PackageRuntime | 第二个 serve 不取得 leadership；在线 CLI 只走 HTTP |
| Source | Package 0 使用随应用发布的源码，revision 为 `deployment`；非零 package 使用数据库 current commit | Cell 生命周期内 revision 固定；review/activation 绑定 exact commit |
| 导入 | 模板进程只预导入 runtime/SDK；Cell 首次使用时导入所需入口 | 模块状态在同一 Cell 的调用间保留；validation 真实导入全部固定入口 |
| 并行与通信 | 每 package 一条写调用 FIFO 和至多一个 Cell；render、admission、frontend.read 只读且不排队；每 Cell 一条多路复用连接；admission callback 可继续调用 SDK | process_url 按并发上限并行，periodic 与 frontend action 独占；只读入口与任何调用并行，跨 package admission 不互相等待；LRU 超过软目标时只退役空闲 Cell；停止一个调用不影响其他 package |
| 统一 SDK | 宿主 register，SDK expose；单次 pickle 与 send_bytes/recv_bytes；无 ctx | 导入不连接，Cell 绑定 client；调用 token 拒绝已结束调用的请求；无 .pyi 或共享内存 |
| 值边界 | 返回值须能在宿主 pickle 解码 | 自定义实例解码失败则本次调用回滚；父进程不导入动态 package |
| 资源 | 宿主唯一 Engine/HTTP pool/browser 管理器/storage/model | 每次调用独立 Session/事务/cookie/context/scratch；正常、失败、取消均清理 |
| Package 事务 | 所有 live 正常返回 COMMIT，异常 ROLLBACK | completed/skipped/deferred/render 一致；序列化先于提交 |
| 提交与停止 | 同一 RunScope 裁决先后，停止路径独立于普通 RPC | 取消先获准拒绝提交；提交先获准确认结果；禁止并发关闭使用中的 Session |
| 两事务窗口 | package 提交后，调用处再结算 processing/schedule | 崩溃可重执行；不把响应失败推断成零副作用 |
| 标准 fetch failure | RunScope 保留确认失败，宿主以四字段 baseline CAS 独立结算 | 与 processing failure 原子提交；deferred/grace 只结算 fetch；自身已知提交的成功可推进 baseline，CAS 拒绝外部新 observation |
| Validation / activation | 前者 prepare+trial 后 ROLLBACK；后者 prepare 与发布事实 COMMIT | exact source；activation current/job/frontend 事实原子提交 |
| Frontier | 单 deque，ID 右入、fast 左入，URL queued/in-flight 排他；所有 Learning 模式共用 fast 调度 | fast 仅 known-COMMIT 后前插，概率小于 1；关闭训练或预测不可用时仍 fast 抓取，不保留无效训练证据 |
| Periodic | plan 选择 package 和模块函数；调用后独立结算 | schedule version/token stale 不覆盖新排期；unknown 按 plan 事实恢复 |
| Capture / render | package 显式写入，唯一 CaptureWriter；Web 验证 graph | GET/POST `CaptureRef` 不混淆；条件保存复用相同版本；replay 无网络 |
| Frontend | source descriptor、同源 revision 地址，每 action 一次调用并进入 package FIFO | stale 409、expired 410；indeterminate action 不自动重试 |
| Drain | 拒绝目标 package 的新调用，等待已接受调用（含排队）完成并清理，退役 Cell，保持 blocked | authoring/update/delete 期间不能启动；退出后按数据库加载 current |
| 删除 | drain 内引用检查与同步数据库删除，之后清理文件 | 引用冲突拒绝；数据库提交后清理失败不恢复 package |
| 超时与关闭 | 协作 cancellation，必要时终止该调用所在 Cell 及已知进程树，宿主继续清理 | 清理完成才报告停止；终止或会话未完成的 Cell 不复用；关闭后释放全部应用资源与 leadership |
| 外部效果 | package 可另开连接、访问网络、文件和创建子进程 | prompt 约定走 SDK；不承诺绕过接口的清理、撤回已发请求或 exactly-once |

运行 deadline、process group/cgroup 和资源登记承担生命周期管理，不改变可信 package 的服务权限。
HTTP/browser/SQL 等宿主操作无法立即取消时，要等待有界超时和安全清理，不能将脚本 PID 消失作为全部清理完成的证据。
