# Fresh Site-AI Package Source Example

> 本文件名只为保留稳定文档链接；这里的普通目录结构不是已退役的 `PackageTree` 数据结构或 snapshot 协议。

平台只要求 `router.py` 与 `lifecycle.py`。下面展示一个包含全部可选 surface 的 package；它不是文件注册表：

```text
package-42/
├── router.py
├── lifecycle.py
├── handlers/
│   ├── __init__.py
│   ├── listing.py
│   └── article.py
├── periodic.py
├── jobs/
│   └── refresh.py
├── frontend.json
├── frontend.py
└── frontend/
    └── dist/
        ├── index.html
        └── assets/...
```

`router.py` 导出 `route(ctx, url)` 并返回带 `can_admit_url/process_url/render` 的 handler；`lifecycle.py` 导出
`prepare(ctx)` 和 `trial(ctx)`。`periodic.py:TASKS`、`frontend.json`与`frontend.py:handle`都可省略。handler、jobs 和 frontend
内部文件完全由package决定，也可在一个文件内实现全部逻辑。

`frontend.json`若存在必须是strict object：

```json
{"name":"example","static_root":"frontend/dist"}
```

它只声明frontend registration，缺失表示不注册；lifecycle没有动态register/unregister。除此之外不存在通用`manifest.json`、编号
crawler、同号codec、逐文件append-only registry或request/action dispatcher。

## Package 0

```text
scripts/site_packages/0/
├── router.py
├── lifecycle.py
├── default_site.py
└── no_fetch_site.py
```

Package 0 是主项目 Git 与当前应用 deployment source 的一部分。runtime 直接读取这份源码；Site-AI workflow/API 不为它创建
candidate、Git revision ref、独立 deployment、source digest 或 current pointer，也不能修改或删除它。

## 非零 Package 的 Source 与 Runtime

```text
ordinary writable candidate directory
└── <job workspace>/...

shared bare packages.git
├── refs/jobs/<job_id>/<claim_epoch>/current
├── refs/jobs/<job_id>/<claim_epoch>/best
└── refs/packages/<package_id>/revisions/<commit_oid>

rebuildable runtime cache
└── runtime/releases/<package_id>/<commit_oid>/...

rebuildable browser bytes
└── frontend/<revision>/...
```

模型只编辑普通 candidate 目录；宿主用 job-private Git index 生成或复用 exact commit，并把
`llm_jobs.candidate_commit_oid` 更新为该 revision。job `current/best` ref 与 immutable revision ref 只维持 Git object
reachability，不表达 current/accepted 业务状态。

非零 package 的当前运行 revision 只由数据库 `site_ai_packages.current_commit_oid` 决定。runtime 从该 commit 的导出缓存加载，
缓存缺失时由 `packages.git` 重建；operation pin commit 直至结束。不存在 moving accepted ref、runtime current pointer、candidate
tree digest、bytes snapshot 或 request-time 整目录完整性扫描。
