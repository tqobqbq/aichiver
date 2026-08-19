# Fresh Site-AI Package Tree Example

平台只要求 `router.py` 与 `lifecycle.py`；下面是一个可包含所有可选 surface 的例子，不是文件注册表：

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
├── frontend.py
└── frontend/
    └── dist/
        ├── index.html
        └── assets/...
```

`router.py` 导出 `route(ctx, url)` 并返回带 `can_admit_url/process_url/render` 的 handler；`lifecycle.py` 导出
`prepare(ctx)` 和 `trial(ctx)`。`periodic.py:TASKS` 与 `frontend.py:handle` 都可省略。handler、jobs 和 frontend 内部文件完全
由 package 决定，也可一个文件实现全部逻辑。

不存在 `manifest.json`、编号 crawler、同号 codec、逐文件 append-only 或 request/action dispatcher。

## 默认 Package 0

```text
scripts/site_packages/0/
├── router.py
├── lifecycle.py
├── default_site.py
└── no_fetch_site.py
```

Package 0 跟随主项目 immutable deployment snapshot，提供默认持续发现和 blacklist-driven no-fetch route。Site-AI workflow/API
不修改或删除它。

## 非零 Source 与 Runtime

```text
shared bare Git
└── refs/packages/42/accepted

candidate root
└── <job-id>/...                         # Git 外，tree digest sealed

runtime releases
└── 42/releases/<immutable-source-id>/... # complete、只读、可从 accepted ref 重建

browser releases
└── <package-revision>/...                # materialized immutable static tree
```

数据库不把 current source revision复制成第二个 truth。worker 按 operation 的 live/candidate/frozen activation/manifest resolver
pin exact snapshot；冲突或不可读时 fail closed。accepted source/browser bytes 只在离线全局 barrier 后物理 GC。
