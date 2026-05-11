# 当前状态与架构债务

本文记录当前已提交代码中的结构现实，避免把目标态或工作树中的未提交改动误读成已经落地的实现。

## 如何阅读本文

每个条目都按以下结构描述：

- 目标结构
- 当前实现
- 偏差说明
- 对后续实现的影响
- 建议收敛顺序

## 1. `application/` 已是规范边界，但根级兼容层仍然存在

### 目标结构

新的编排代码应集中在：

- `src/webarchiver/application/archive_service.py`
- `src/webarchiver/application/script_execution.py`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/application/generated_workflow.py`

根级同名模块应只保留导入兼容责任。

### 当前实现

- `src/webarchiver/service.py`、`src/webarchiver/frontier_runner.py`、`src/webarchiver/generated_workflow.py`、`src/webarchiver/script_service.py` 仍然作为兼容入口存在
- 仓库内部主要行为测试已迁到 `src/webarchiver/application/` 入口，根级模块不再作为默认实现入口
- `src/webarchiver/api/runtime.py` 是 API route 共享 service 组装点，生成脚本 workflow 与 API runtime 的 `archive_service` 共用同一个实例

### 偏差说明

文档已经把 `application/` 作为主边界，但外部调用方仍可能通过旧根级导入路径使用这些服务。

### 对后续实现的影响

- 外部调用方仍可能继续使用旧导入路径
- 后续新增代码仍需要边界测试防止重新把编排逻辑放回根级

### 建议收敛顺序

1. 新代码只走 `application/`
2. 根级模块继续保持 thin compatibility facade
3. 新增行为测试默认导入 `webarchiver.application.*`

## 2. API 文件存在不等于 API 已挂载

### 目标结构

对外可用 API 必须以 `src/webarchiver/api/app.py` 的 mounted surface 为准。

### 当前实现

- `src/webarchiver/api/app.py` 仍然挂载多个过渡 API 面，包括 `routes_extractors.py`
- `routes_workspaces.py` 在当前已提交树中不存在
- `routes_extractors.py` 仍存在并以 `/api/extractors` 挂载，当前只返回轻量占位列表
- `routes_router.py` 只保留 router map 读取与 preview；旧 register 行为仍有历史 helper 残留，不能把文件存在误读成推荐路径

### 偏差说明

如果只靠目录扫描，很容易把“有文件”误读成“接口已经上线”，也容易把工作树里的未提交删除误读成 clean checkout 事实。

### 对后续实现的影响

- 文档会高估或低估产品面
- operator quickstart 可能给出错误入口
- 前端或集成方可能对接占位能力

### 建议收敛顺序

1. 文档一律以 `api/app.py` 为准
2. 测试验证 mounted 与 unmounted 差异
3. 再决定哪些轻量面要补成真实能力或正式删除

## 3. governed route package 主路径与旧 router 回退路径并存

### 目标结构

默认主路径应为：

- registry-backed route package selection
- trial package governance
- worker-based isolated trial execution

### 当前实现

- `src/webarchiver/route_packages/` 和 `src/webarchiver/worker/` 已经形成治理主线
- `scripts/router.py` 仍然作为外部 Python router 回退路径存在
- `src/webarchiver/routes/` 与 `script_routes` 相关代码也仍然存在
- `router_admin.py`、`script_generation.py` 等根级历史模块仍存在，属于兼容或过渡面，不是新编排实现入口

### 偏差说明

当前仓库同时保留了三类路由观念：

- route package 选择
- 外部 Python router 文件
- 历史 DB-backed `script_routes`

### 对后续实现的影响

- 路由真相容易被误读
- 文档、实现和测试可能站在不同路由模型上

### 建议收敛顺序

1. 明确 route package 是治理主路径
2. 把 `scripts/router.py` 讲清楚为兼容回退
3. 明确 `script_routes` 是保留、桥接还是退休

## 4. 历史模块仍需逐步清理

### 目标结构

根级历史模块和旧身份、持久化、脚本桥接代码应被明确分类：保留、兼容、迁移或删除。

### 当前实现

这些文件在当前已提交树中仍然存在，不能记录为“已删除”：

- `src/webarchiver/auth/password_auth.py`
- `src/webarchiver/auth/permissions.py`
- `src/webarchiver/auth/tokens.py`
- `src/webarchiver/config.py`
- `src/webarchiver/persistence.py`
- `src/webarchiver/script_persistence.py`
- `scripts/system/shared_storage.py`

### 偏差说明

工作树中可能存在清理这些文件的未提交改动，但只要它们没有进入提交，就不属于本文的当前事实。

### 对后续实现的影响

- 文档若提前宣称删除，会误导 review、release note 和 operator 指引
- 后续清理应配套提交实现、文档和测试

### 建议收敛顺序

1. 每次删除历史模块时，同步提交实现删除、导入修复和文档更新
2. 文档测试尽量验证文件存在或不存在，而不是只断言一句话出现
3. 未提交工作树状态不要写成 clean checkout 事实

## 5. 当前最值得记住的三条事实

- `application/` 是仓库内部默认编排入口。
- 根级 orchestration 模块仍保留为兼容入口，不能假设外部旧导入已经消失。
- 当前 API 现实以 `src/webarchiver/api/app.py` 为准。
