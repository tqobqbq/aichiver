# Package 源码示例

平台要求 `router.py` 与 `lifecycle.py`；其余内部模块由 package 自己组织。下面只是固定入口示例，
完整规则见 [Runtime 合同](../site-ai-package-runtime-contract.md)。

```text
package-42/
├── router.py
├── lifecycle.py
├── site.py
├── periodic.py          # 可选
├── frontend.py          # 可选
├── frontend.json        # 可选 registration
└── frontend/
    └── dist/
        ├── index.html
        └── assets/...
```

`site.py` 可以使用默认 SDK 实现，也可以替换其中的 hook 或方法：

```python
from site_package_sdk import DefaultSiteScript

SITE = DefaultSiteScript()
```

`router.py` 在模块级导入自己的实现，并在 Cell 内执行目标方法：

```python
from .site import SITE


def select(url: str, function_name: str, kwargs: dict[str, object]):
    return getattr(SITE, function_name)(**kwargs)
```

有多个站点实现时，用 `url` 选择相应单例。不要向宿主返回单例本身。默认 SDK 方法包括 `can_admit_url`、
`process_url`、`capture_url`、`render`，只接收业务参数；宿主能力通过 `site_package_sdk` 模块函数使用。

`lifecycle.py` 必须定义两个同步函数，并返回 `None`：

```python
def prepare() -> None:
    # 在此创建或调整 package 自建表、注册 periodic plan。
    pass


def trial() -> None:
    # 在此断言关键解析和持久化行为。
    pass
```

validation 真实导入所有存在的固定入口后执行 `prepare → trial`，根事务始终回滚。activation 对 exact reviewed
commit 只执行 `prepare`，并与 current source 及发布事实一起提交。HTTP、文件和额外连接的效果不随其回滚。

`periodic.py` 和 `frontend.py` 定义普通公开函数 `def function_name(**kwargs)`。plan 的 task name 或 frontend
请求的 action name 选择该函数；两个模块首次使用才导入，之后与 router 共用 Cell。缺失模块正常表示该可选入口不可用。

可选 `frontend.json`：

```json
{"name":"example","static_root":"frontend/dist"}
```

缺失表示不注册 frontend。浏览器文件必须在 source commit 中，activation 只物化已提交的 bytes，不运行构建；
lifecycle 不提供动态 frontend register/unregister。

## Package 0

```text
scripts/site_packages/0/
├── router.py
├── lifecycle.py
├── default_site.py
└── no_fetch_site.py
```

Package 0 随主项目 Git 与应用 deployment 发布。router 根据 blacklist 选择默认单例或 no-fetch 单例；
no-fetch 不准入 URL，manual GET/POST 不发起网络抓取。Site-AI workflow 不修改或删除 Package 0。

## 非零 package 的 source 与运行数据

```text
<package state root>/
├── packages.git/
│   ├── refs/jobs/<job_id>/<claim_epoch>/current
│   └── refs/packages/<package_id>/revisions/<commit_oid>
├── candidates/<job_id>/claims/<claim_epoch>/work/...
├── resources/<package_id>/...
└── runtime/
    ├── releases/<package_id>/<commit_oid>/...
    ├── pycache/...                 # Cell 的字节码缓存，可重建
    └── frontend/releases/...
```

模型编辑普通 candidate 目录；宿主提交 exact commit，并把 `llm_jobs.candidate_commit_oid` 更新为该 revision。
Git refs 维持对象可达性，`site_ai_packages.current_commit_oid` 决定当前运行 source。export 缺失时可由 Git 重建。

`current.resources()` 指向 source 之外的持久目录，跨调用和 revision 保留，也不因 validation 回滚而删除。
`current.scratch()` 只属于当前调用。一个 Cell 固定加载一个 source revision，更新通过 drain 关闭整个旧 Cell 后，
在下一次调用中懒加载新的 current commit。
