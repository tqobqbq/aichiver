# 候选审核的可写存储快照

候选预览使用 Btrfs 可写子卷快照。正式数据库、归档和 package 文件必须位于同一个子卷：

```text
snapshot-volume/
  live/                 # 一个 Btrfs 子卷
    postgres/           # 独立 PostgreSQL 集群，包含 pg_wal
    artifacts/
    packages/
  previews/             # 普通目录，不能位于 live 内
    review-<uuid>/      # 每次试运行的可写子卷
```

配置 `AICHIVER_SITE_AI_SNAPSHOT_ROOT` 为 `live` 的绝对路径，归档与 package 设置分别指向
其 `artifacts/` 和 `packages/`。启用文件系统 qgroups。未配置时不能启动预览，不回退到全量复制。
PostgreSQL 使用系统安装的匹配主版本工具 `/usr/lib/postgresql/<major>/bin`。
正式与试运行集群的 WAL、数据文件必须在子卷内，不支持外置 WAL、外部表空间或嵌套数据子卷。

创建快照是文件系统的一次原子操作。分支 PostgreSQL 从同一时点的数据文件和 WAL 执行崩溃恢复，
并通过专属 Unix socket 服务试运行，不开放数据库 TCP 端口。分支使用独立配置，关闭归档、复制连接
和自动 vacuum，防止连接正式实例或产生不必要的维护写入。数据库变更和归档文件引用因此来自同一个快照。
这不替代备份；任意 Python 与真实网络请求也不因数据库快照而获得外部副作用回撤能力。

最终提交自动验证直接读取快照内 Git 仓库的候选 commit，在分支内执行结构检查、所有固定入口导入、`prepare → trial`，并提交结果。
分支取消快照时尚未结束的工作流，使试运行可以访问目标和关联 package，保留终态历史、LLM 执行记录和调度游标。
验证报告携带 `snapshot_id`，与候选 commit、审核 epoch 一起标识这次运行。验证完成后关闭 PostgreSQL
和运行进程，保留快照数据；待审核候选不各自常驻数据库进程。

审核页自动打开这次验证的前端，重新启动私有 PostgreSQL 和运行时，使用分支中已经激活的候选版本。
打开、刷新、暂停、闲置 30 分钟及服务重启均不重复执行 prepare/trial，也不丢失已提交的交互操作。
候选改变、审核结束或明确重新验证后才删除旧分支。删除后由清理线程等待配额计数归零再删除 qgroup。
恢复只接受已有完整验证凭证且仍匹配待审核任务的快照；未完成的验证不会冒充成功。

“重新验证并重建数据”创建新快照，重新执行完整验证，旧交互数据会被丢弃。缺少匹配快照时，审核页提供该操作，由操作者显式发起。
作者主动调用候选工具的 `--validate` 仍是独立的回滚检查点，并非最终提交验证。
正式发布仍在正式库执行 `prepare`，不会把试运行数据合并回去。

默认 `AICHIVER_SITE_AI_SNAPSHOT_MAX_EXCLUSIVE_BYTES=8589934592`（8 GiB），限制每个分支的独占数据量。
引用量包含共享块，独占量与逻辑新增记录字节数不同；索引、WAL、维护、原始库改写后保留的旧块都会影响空间。
文件系统元数据另计，qgroup 统计按事务刷新。审核页每 30 秒读取空间元数据，运维监控每分钟记录分支数量、
独占量与卷空闲量。多个分支共享的历史块不能简单用独占量求和算出全部额外成本，应同时观察卷总量。
子卷的块由内核异步释放；清理线程只在已删除子卷的配额计数全部归零后删除其 qgroup。
提前销毁非零 qgroup 会使 Linux 6.8 的配额计数失效。若检测到配额不一致，前端报告统计异常，
新预览拒绝启动；运维可执行 `btrfs quota rescan -w <挂载点>` 修复计数，不需要复制数据。
首次显示空间统计前提交一次文件系统事务，之后按周期读取，不逐次强制同步。

当前主机的 ext4 根卷已占满 LVM 分配空间，部署使用 `/var/lib/aichiver/snapshots.img` 稀疏文件承载 Btrfs，
挂载到 `/var/lib/aichiver/snapshots`，逻辑容量 512 GiB，磁盘按实际写入分配。没有修改现有分区或其他项目的 PostgreSQL。
首次迁移需要一次数据库导出恢复与文件迁移，后续启动预览无需复制整个数据库或归档。
批量恢复结束后执行一次 `CHECKPOINT`，避免首批快照回放整次导入；常规验证不强制正式库做检查点。
独立数据库由 `aichiver-postgresql.service` 管理，监听 `127.0.0.1:15432`。
`var-lib-aichiver-snapshots.mount` 负责持久挂载，Aichiver 对挂载和数据库建立 systemd 启动依赖。

镜像的逻辑空闲空间不能替代宿主 ext4 的真实空闲空间，两者都需要监控。扩容时先确认宿主容量，
扩展镜像文件，再更新 loop 设备容量并执行 `btrfs filesystem resize max`。未来可将同一布局迁移到专用
Btrfs 磁盘，应用层和快照流程不需要变化。文件镜像比原生数据卷多一层 I/O，容量增长后优先使用专用卷。

首次切换的数据库导出、配置备份与迁移证据保留在 `work/operations/current-snapshot-change.json` 指向的目录。
2026-11-12 已核对并清理共享 PostgreSQL 5432 上的旧正式库及重复归档文件，当前正式库仍在 15432。
恢复旧现场需要使用保留的数据库导出；若回退当前业务，必须先迁回正式环境后续产生的增量。
扩容和保守清理记录见本机 `work/operations/20261112t115737z-monitor-storage-maintenance/README.md`（Git 忽略）。

隔离验证使用小型真实 PostgreSQL/浏览器测试，不做极限压测：

```sh
rtk proxy env AICHIVER_TEST_SNAPSHOT_ROOT=/var/lib/aichiver/snapshots/tests \
  python3 -m pytest -q -m integration tests/integration/authoring/preview/test_review_snapshot.py tests/integration/authoring/preview/test_review_preview.py
```

测试覆盖未 checkpoint 的已提交数据恢复、跨表查询、双向写入隔离、文件块共享、交互刷新、验证与审核只执行一次生命周期、暂停/闲置/SIGKILL 后恢复、明确重验、审核完成后清理及失败诊断。
