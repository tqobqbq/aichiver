# Fresh Site-AI Package Tree Example

平台只要求 `router.py` 与 `lifecycle.py`。下面是一个合法 package 示例，不是额外命名约束：

```text
package-42/
├── router.py
├── lifecycle.py
├── handlers/
│   ├── __init__.py
│   ├── listing.py
│   └── article.py
├── templates/
│   └── article.html
└── fixtures/
    └── article.json
```

`router.py` 导出 `run(ctx, request)`；`lifecycle.py` 导出 `LIMITS`、`prepare(ctx)` 和 `trial(ctx)`。
`handlers`、`templates`、`fixtures` 的名称和关系完全由 package 决定，也可以不存在。

以下组织同样合法：

- 一个 Python 文件实现全部逻辑；
- 多层 package模块和任意普通资源文件；
- 自选的codec/template格式；
- crawler与codec数量不同、无绑定，或完全不用codec；
- 后续 accepted candidate删除、重命名或改写任何内部文件。

不存在 `manifest.json`、编号 `N.py`、同号 `N.codec.html`、逐文件append-only、`plans.py:func`注册或
逐文件数据库状态。logical crawl-plan `entrypoint`只作为request数据传给router。

## 默认 package 0

```text
scripts/site_packages/0/
├── router.py
└── lifecycle.py
```

`0/`跟随主项目 Git并由fresh bootstrap创建对应active DB row。Site-AI workflow/API不修改或删除它。

## 非零 package source 与 runtime

非零 source truth不在主项目工作树：

```text
shared bare Git
└── refs/packages/42/accepted

candidate root
└── <job-id>/...                    # Git 外，digest 固定

runtime releases
└── 42/
    ├── releases/<immutable-id>/... # complete、只读、可从 ref 重建
    └── current                     # 只指向 complete release
```

数据库不保存commit OID或package路径。accepted ref表示代码已人工接受；只有package状态为active且
runtime snapshot有效时才可路由。runtime directory是可重建export，不可反向当成源码或绕过审核修改。
