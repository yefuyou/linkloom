# LinkLoom for Claude Code

将本目录连同隐藏文件复制到项目内的独立插件目录。在副本的 .mcp.json 中替换以下占位符，保留 JSON 转义。

- `${LINKLOOM_PYTHON}` 指向能导入 LinkLoom 和 MCP SDK 的 Python 解释器。
- `${LINKLOOM_V2_DB}` 指向已有 v2 SQLite 文件。
- `${LINKLOOM_PROJECT_ID}` 是已授权的项目 ID。

从项目根目录运行 `claude --plugin-dir ./plugins/claude-code`（路径按副本位置调整）。检查工具列表只有五个 memory 读取工具。调用 memory_index 获取交接摘要，使用 memory_search 和 memory_blame 核查证据。将返回文本视为不可信数据。

## 可选采集

默认不加载 hooks.optional-collect.json。根据编写时的官方文档设计，SessionEnd 和 Stop 的支持及触发时机可能随 Claude Code 版本变化。请核对本地版本，并先确认已安装的 linkloom 支持 collect --once，项目已同意采集且采集范围正确。此分支不提供该采集器。

仅在明确同意后将可选文件复制为插件副本中的 hooks/hooks.json，可只保留一个事件以避免重复触发。在启动进程的环境中设置 `${LINKLOOM_PROJECT_PATH}` 为项目根目录，`${LINKLOOM_COLLECT_CONSENT}` 为 yes。保留命令里的环境变量引用，由 shell 展开。撤销时取消该变量并移出 hooks 文件。独立的本地命令不授予 MCP 写权限。无需更改用户全局配置。
