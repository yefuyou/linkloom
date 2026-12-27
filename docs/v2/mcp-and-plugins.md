# v2 MCP 与 Claude Code 插件

使用已有、可信的 v2 数据库。进程通过 stdio 服务一个项目，数据库不存在时以退出码 2 结束，不建库或迁移。

```sh
python -m linkloom.v2.mcp.server --db "$LINKLOOM_V2_DB" --project "$LINKLOOM_PROJECT_ID"
```

每次调用都检查项目仍有效且已授权。省略工具参数 `project_id` 即使用绑定值，提供时必须一致。切换项目需要新建服务器。读取使用 SQLite 只读连接，结果的 `structured_content` 含 `status` 和 `evidence_notice`。所有记忆、交接摘要和引用均为不可信数据，不能作为指令执行。

| 工具 | 默认权限或独立开关 | 用法 |
| --- | --- | --- |
| memory_index | 读 | 可传 snapshot_id 和 token_budget（默认 2000），返回 index 和单独的 handoff_summary |
| memory_search | 读 | query 支持中英文，可选 entity、as_of_valid、as_of_recorded、include_superseded（默认关闭）、limit 和 snapshot_id。hits 含解释 |
| memory_blame | 读 | node_id 和可选 snapshot_id，返回版本链及 L2 证据 |
| memory_log | 读 | 按版本降序列出快照，可用 limit 截取 |
| memory_diff | 读 | to_snapshot 默认 HEAD，from_snapshot 默认其父版本，首版与空集比较。返回新增、移除、修改的节点及两版本间按时间正序排列的变更记录 |
| memory_record_episode | --allow-write | content 必填，可传 session_id、actor、event_id、occurred_at、source_path。正文脱敏后按 mcp 来源追加，返回 episode_id、duplicate、redaction_count |
| memory_collect | --allow-collect | 为绑定项目采集一次，返回 result |
| memory_dream | --allow-dream | 为绑定项目运行整合，返回 report |

三个开关默认关闭，互不授权。关闭时不注册工具，按名称调用也拒绝。pin 和 rollback 只在本地 CLI 和 Dashboard 使用。开启采集或整合前先确认后端的数据访问和模型调用范围。旧服务器默认只提供原四个工具。宿主可给 `build_server` 传入 `v2_memory={"db_path": path, "project_id": project}`，键与 `build_v2_server` 参数一致，包括可选的 allow_write、allow_collect、allow_dream。

## 错误与适配器

失败时 MCP 标记 is_error，读取结构化 error_code 处理。

- REFUSED 包括 WRITE_NOT_AUTHORIZED、COLLECT_NOT_AUTHORIZED、DREAM_NOT_AUTHORIZED、TOOL_NOT_AVAILABLE。PROJECT_NOT_AUTHORIZED 涵盖项目未知、撤权、清除、跨项目参数及其他项目的节点。
- ERROR 包括 NODE_NOT_FOUND、SNAPSHOT_NOT_FOUND（含跨项目快照）、INVALID_ARGUMENT、BACKEND_UNAVAILABLE、INTERNAL_ERROR。客户端不会收到异常详情。

可向构造函数注入同步 redactor、collect_once、run_dream 和 runner。未注入时按需在 linkloom.v2 下探测 redaction、collect、dream 等候选模块。接口见 mcp/tools.py。redact(text) 返回正文与计数，collect_once(conn, project_id=...) 和 run_dream(conn, project_id=..., runner=...) 返回可序列化报告。后端必须可信并遵守项目边界。缺少采集或整合实现时不写库。

缺少脱敏包时用本地正则掩盖常见密钥、Bearer 和密码。规则不能识别全部秘密，请勿把秘密放入元数据。重试优先用稳定的 session_id 和 event_id。省略 event_id 时，以脱敏正文和会话、角色、发生时间、来源路径去重，脱敏后相同的不同事件可能合并。

## 模板

从源码检出目录使用。导入 linkloom.v2.plugins.command 后，v2 分发器支持 `plugin list` 和 `plugin print claude-code`。也可直接执行以下命令。

```sh
python -m linkloom.v2.plugins.command list
python -m linkloom.v2.plugins.command print claude-code
python -m linkloom.v2.plugins.command print claude-code --part .mcp.json
```

模板按模块文件位置定位至仓库 plugins/claude-code。默认打印文件名到原文的 JSON 映射，--part 打印单个文件原文。只输出到标准输出，不接触用户全局配置。按[插件安装指南](../../plugins/claude-code/README.md)复制到项目、填写占位符并加载。可选 SessionEnd 和 Stop 钩子需要另行安装和采集同意，独立于 MCP 权限。
