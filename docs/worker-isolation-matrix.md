# Site-AI Invocation Boundary Matrix

Fresh Site-AI不使用旧trial worker、trial schema或child-owned DB connection。当前 executor 是
`site_ai/invocation_supervisor.py` + `invocation_child.py` + `db_broker.py`，child hello 会自检关键隔离事实。
下表区分代码实现与部署前必须取得的端到端证明；缺少证明时执行应fail closed。

| Boundary | Fresh implementation | Required production proof |
|---|---|---|
| Source | accepted immutable package tree；candidate按digest固定 | child只看见本次只读snapshot，看不到candidate、bare Git、其他package或主项目Git |
| Process tree | delegated cgroup v2 + PID/mount namespace；cleanup使用`cgroup.kill` | memory/PID控制器已启用，double-fork无法逃逸，hook后`populated=0`且child已reap |
| Identity | 与platform不同的runtime UID/GID、清洁environment/fd | 无宿主credential、项目source、DB fd或privileged capability泄漏 |
| Filesystem | package只读，invocation scratch独立 | scratch容量确实执行、结束可清理、package不能写source或宿主持久目录 |
| Database | spawned broker process为每个invocation新建并独占physical connection/root transaction | child无DSN；SQL只能经broker；事务/会话/role/cluster/server-file命令被拒绝 |
| DB cleanup | 关闭broker ingress、清空RPC后rollback/COMMIT，再关闭physical connection | late RPC被fence；无论成功失败都关闭连接，并证明对应PostgreSQL backend已消失；不回池 |
| Time | 一个monotonic deadline覆盖import、hook、RPC、helper和cleanup | timeout也能清空进程/RPC并在COMMIT前rollback；无隐藏第二套deadline |
| Memory/PIDs | effective `memory_bytes` / `pids`写入cgroup | readback一致，OOM/PID耗尽fail closed且不留下child |
| Output/RPC | effective `result_bytes`、`log_bytes`、`rpc_bytes` | stdout/stderr/result/SQL params/rows全部有界，overflow在COMMIT前失败 |
| Network | package及子进程进入无egress独立network namespace；经只读挂载目录中的pathname Unix socket新连宿主helper/DB broker；实际公网连接由helper worker使用`direct`/`pool:auto`/opaque route | child除stdio外无继承fd；普通INET socket无法到达宿主loopback或公网，raw socket因五组capability全零不可用，subprocess继承同一边界；`direct`只表示宿主helper直连 |
| Plan budget | host-only budget在四种network/archive helper dispatch前预扣`max_fetches`，`max_seconds`收紧monotonic deadline | 失败attempt也计数；候选catch不能清exhaustion latch；仅可证明的正常耗尽按continued结算 |
| Human review | validation后人工accept才发布 | 审核期间无transaction/gate；同时明确candidate已能读表并向获准公网helper发送数据，不是保密边界 |

旧process-group+`RLIMIT_AS`、trial DB URL/search path和受限trial role不满足fresh契约，也不能作为Linux
boundary不可用时的fallback。真实PostgreSQL、delegated cgroup、bubblewrap、独立UID/GID和crash injection
integration test通过之前，文档与readiness都不得声称production isolation已完成。
