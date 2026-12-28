# 记忆演变看板（本地 Web UI）

本机运行的只读为主的看板，用来查看、核对和控制 LinkLoom v2 记忆（Spec §6.1）。

## 启动

```bash
linkloom dashboard [--db PATH] [--port 8765] [--host 127.0.0.1] [--project ID]
```

- `--db` 默认 `LINKLOOM_V2_DB`，否则 `~/.linkloom/v2/memory.db`。
- `--host` 只接受 `127.0.0.1`，其它值（`0.0.0.0`、`::`、局域网地址、`localhost`）退出码为 2。
- `--project` 指定首屏打开的项目；省略时用上次选择或第一个项目。
- 静态文件随包目录提供（`linkloom/v2/dashboard/static/`）。当前 `pyproject.toml` 的 package-data 尚未包含它们，仓库内运行或可编辑安装（`pip install -e .`）可直接使用；打包发布前需要补上这一项。

## 视图

| 视图 | 内容 |
|---|---|
| 工作台 | 当前项目、最近一次整理状态、§0.4 交接摘要（六个分区）、「复制到新会话」。整理失败时同时显示失败时间和上次成功时间，摘要仍是 HEAD（上次成功）的结果。「待确认迁移记忆」用虚线框和「来自导入，尚未确认」标出，不会混入「当前决定」。缺少依据的字段显示「未知」。 |
| 想法与代码时间线 | 按生效时间倒序；旧结论 → 新结论、来源快照与会话、状态（已演进 / 长期生效 / 已锁定 Pin / 已归档）；按类型筛选；展开看 L2 原文（路径:行号、已脱敏片段）。 |
| Dream 快照 Diff | 类似 `git log` 的快照列表，选择后查看 ADD / SUPERSEDE / COEXIST / DISCARD / NORMALIZE / PROMOTE / DEMOTE / PIN / UNPIN / ROLLBACK 的前后内容、原因和证据。 |
| L0 顶层预算 | 各分区条目的 token、总占用 / 2000、Pin 占用 / 1400。 |
| 设置 | 采集授权与外发授权开关；清除项目。 |

## 操作

- **Pin / Unpin**：时间线中对活跃节点选择 `l1` 或 `l0` 后锁定。`l0` 超过 1400 token 返回 409 并提示取消其它置顶或改用 `l1`。
- **Rollback**：快照列表中「回滚到此」，需在对话框确认。生成新快照（`trigger=rollback`），历史全部保留；API 要求请求体 `{"confirm": true}`，回滚到当前 HEAD 返回 400。
- **授权**：采集授权对应 `projects.authorized`，关闭后该项目的记忆不再返回，但设置页仍可重新授权。外发授权没有数据库列，保存在数据库旁的 `<db>.dashboard-settings.json`，默认关闭。
- **清除项目**：对话框说明源日志和外部备份不受影响，输入项目 ID 后才能点击；API 要求 `{"confirm": "<project_id>"}`。

## API

所有项目接口都按项目隔离，其它项目的节点或快照 ID 一律返回 404。

`GET /api/projects` · `/api/projects/{pid}/overview` · `timeline?kind=` · `nodes/{id}/evidence` · `snapshots` · `snapshots/{sid}/diff` · `l0` · `search?q=` · `settings`

`POST /api/projects/{pid}/nodes/{id}/pin|unpin` · `snapshots/{sid}/rollback` · `settings` · `purge`

错误以 `{"error": "..."}` 返回：`LookupError` 404，`ValueError` 400，`PermissionError` 403，L0 预算 409，不返回堆栈。

## 本机安全模型

- 只绑定 `127.0.0.1`。
- 每个请求校验 `Host`（`127.0.0.1` 或 `localhost`，端口须与服务一致），防 DNS rebinding。
- 写方法（POST/PUT/PATCH/DELETE）：`Origin` 必须是本服务的 `http://127.0.0.1:<port>` 或 `http://localhost:<port>`（`null` 与外站拒绝）；无 `Origin` 时 `Sec-Fetch-Site` 只能缺省、`same-origin` 或 `none`；并要求 `Content-Type: application/json`，使跨站表单无法提交。
- 响应带 `Content-Security-Policy: default-src 'self'`（无内联脚本与样式）、`frame-ancestors 'none'`、`nosniff`、`Referrer-Policy: no-referrer`。
- 前端所有动态文本用 `textContent` / DOM 创建写入，服务端只返回 JSON，不把记忆文本拼进 HTML。

## 与 #157 检索的关系

看板在每次请求时尝试导入 `linkloom.v2.retrieval`：存在则使用它的 `load_l0`、`search_l1`、`blame` 和交接摘要函数（同时兼容 `render_handoff_summary(summary)` 与新的 `format_handoff_summary(summary)` 两种命名）；不存在则使用 `DashboardRetrievalAdapter`，它签名一致，只依赖 #153 存储和 #158 `versions`。接口响应中的 `backend` 字段为 `retrieval` 或 `adapter`，指明当前使用的后端。

测试默认走 adapter；设置环境变量 `LINKLOOM_157_SRC` 指向包含 `linkloom/v2/retrieval` 的 `src` 目录，可额外验证真实 #157 路径。
