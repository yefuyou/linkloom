# DreamTapir v1 前端接入

## 启动与请求

在仓库根目录运行 `python -m pip install -e .`，然后任选一条命令。

```sh
linkloom web
linkloom dashboard --no-browser
linkloom v2 web --db ./memory.db --port 0 --host 127.0.0.1
linkloom v2 dashboard --port 8765
```

默认打开浏览器。只监听 127.0.0.1，默认端口 8765，端口 0 由系统分配。以终端打印的 URL 为准。`/` 继续提供原仪表盘，旧版 `/api/projects` 等接口仍使用个人库。Track 2 应使用下表中的相对路径，统一加前缀 **/api/v2**。

同源调用，写请求使用 `Content-Type: application/json`，无参数时发送 `{}`。导入预览和提交还支持浏览器 FormData，多次追加同名字段 `files`，由浏览器设置 boundary。两条导入接口的请求体上限为 64 MiB，其余为 64 KiB。成功返回 HTTP 200，列表直接返回数组。错误形如 `{"error":"未找到","code":"not_found"}`，400 invalid_request 表示输入无效，404 not_found 表示路径或对象不存在，409 conflict 表示决定冲突、库冲突或访问已撤销。HTTP 层也可能返回 403、405、413、415。

## 工作区

个人库优先使用 --db，其次 LINKLOOM_V2_DB，默认 ~/.linkloom/v2/memory.db。演示库位于同目录，文件名为 demo.db，自定义库名对应 <stem>.demo.db。模式写入个人库旁的 <文件名>.workspace.json，默认 personal。切换后清空前端缓存并重新读取列表。产品数据限于当前库中经本接口导入的 workspace 对话及其整理结果。

| 方法与路径 | 请求 | 返回 |
|---|---|---|
| GET /workspace/status | 无 | Workspace |
| POST /workspace/mode | `{"mode":"demo"}` 或 `{"mode":"personal"}` | Workspace，空演示库自动填充虚构示例 |
| POST /workspace/demo/reset | `{}` | 重建演示库并进入 demo，返回 Workspace，个人库不变 |
| GET /review/stats | 无 | Stats |
| GET /import/guide | 无 | `{"chatgpt":"…","claude_code":"…","codex":"…","privacy":"…"}`，只提供说明，不扫描目录 |

Workspace 包含以下全部字段。Stats 省略 mode、is_empty、三个文件名和 suggestion_count。sessions 是会话数，suggestion_count 是待决定数。文件名不含目录。

```json
{
  "mode":"personal","is_empty":true,"db_file":"memory.db",
  "personal_db_file":"memory.db","demo_db_file":"demo.db",
  "episode_count":0,"organized_count":0,"unorganized_count":0,"sessions":0,
  "knowledge_count":0,"project_count":0,"idea_count":0,"suggestion_count":0,
  "pending_suggestions":0,"accepted_suggestions":0,"dismissed_suggestions":0,
  "model_status":{"available":true,"provider":"codex","reason":null}
}
```

## 导入和检索

用户显式选择 UTF-8 文件。ChatGPT 在 Settings > Data controls > Export data 导出并解压 conversations.json。所有分支按父节点优先、子节点列表顺序导入。也支持扁平消息数组、带 messages 的会话数组、Claude Code 或 Codex JSONL 和按空行分段的 txt/md。没有会话 ID 时文件名参与标识。

两步均传相同的文件或 JSON，服务端不缓存预览内容。

```json
{"files":[{"filename":"note.txt","content":"第一段原文"}]}
```

- POST /import/preview 只读。format 为 chatgpt、claude_code、codex、note 或 unknown。无法解析的文件在 files 元素中附带 error。redaction_count 按命中次数计，redactions 按消息列出，index 从 0 开始，preview 已脱敏。

```json
{"files":[{"filename":"note.txt","format":"note","sessions":1,"messages":1}],
 "sessions":1,"messages":1,"formats":["note"],"redaction_count":0,
 "redactions":[],"new_count":1,"duplicate_count":0}
```

  redactions 元素形如 `{"filename":"a.txt","session":"a.txt","index":0,"kinds":["api_key"],"preview":"[REDACTED]"}`。
- POST /import/commit 原子提交，解析失败整批回滚。按格式、会话、消息 ID 或位置、脱敏正文去重。返回 `{"imported_count":1,"skipped_duplicates":0,"sessions":1,"redaction_count":0,"episode_ids":["e"],"unorganized_count":1}`，只列新 ID。
- GET /episodes?organized=false&session_id=s&limit=100&offset=0 返回 Episode 数组。过滤可省略，organized 可选 true 或 false。按导入顺序分页，limit 默认 100，最大 1000。
- GET /search?q=索引 返回 `{"query":"索引","episodes":[],"items":[]}`。按字面搜索，原文三字符起使用 trigram，短词和条目字段使用转义 LIKE。

Episode 示例，缺少源时间时 date 使用入库时间。

```json
{"episode_id":"e","speaker":"user","date":"2026-01-01T00:00:00+00:00","source":"import",
 "session_id":"s","title":"会话标题","content":"第一段原文","ingest_seq":1,"organized":false}
```

## 整理

POST /dream/run 发送 `{}`，同步等待完成。可并行 GET /dream/status 查询最近一次运行。两者返回相同结构，首次运行前没有 run_id。organized_count 为本次处理数，unorganized_count 是当前剩余数。

```json
{"run_id":"r","status":"pending_model","organized_count":0,"unorganized_count":1,
 "model_status":{"available":false,"provider":"cli","reason":"模型不可用"},
 "started_at":"2026-01-01T00:00:00+00:00","finished_at":"2026-01-01T00:00:01+00:00","error":"模型不可用"}
```

idle 表示尚未运行，running 表示执行中，succeeded 表示已处理，failed 表示保存失败。未开始或未结束的时间为 null，正常时 error 为 null。模型检测不发网络请求。运行时会把脱敏后的待整理对话交给所选推理工具，工具可能调用远程模型。默认使用本地 CLI，显式配置 LINKLOOM_V2_RUNNER=api 时使用 API。缺少模型、超时、异常或无效响应返回 pending_model，保留待整理状态，允许搜索、手动整理及重试。通过校验的输出只保留原文可核对的引用。整理成功可能没有可提取的条目。

## 条目和关联

Item 示例。kind 为 knowledge、project 或 idea，origin 为 manual 或 model。ID 为不透明字符串。evidence 中的 title 是原会话标题。

```json
{"item_id":"k","kind":"knowledge","title":"索引","summary":"组合索引","method":"创建组合索引",
 "next_step":"","status":"active","created_at":"2026-01-01T00:00:00+00:00",
 "updated_at":"2026-01-01T00:00:00+00:00","origin":"manual",
 "evidence":[{"episode_id":"e","quote":"创建组合索引","speaker":"assistant",
 "date":"2026-01-01T00:00:00+00:00","source":"import","session_id":"s","title":"查询优化"}]}
```

| 方法与路径 | 请求 | 返回 |
|---|---|---|
| GET /knowledge | 无 | knowledge 的 Item 数组 |
| GET /projects | 无 | project 的 Item 数组 |
| GET /ideas | 无 | idea 的 Item 数组 |
| POST /knowledge | `{"title":"索引","summary":"组合索引","method":"创建组合索引","episode_ids":["e"]}` | Item，引用的原文转为已整理 |
| POST /projects | `{"title":"优化查询","kind":"project","next_step":"压测","episode_ids":["f"]}` | Item，kind 也可为 idea，引用的原文转为已整理 |
| GET /projects/{id} | 项目或想法 ID | Item 加 linked_knowledge 数组，每项为 Item 加 link_id、link_method |
| PATCH /projects/{id} | `{"next_step":"复测","status":"done","title":"查询优化"}`，至少一项，均为字符串 | 更新后的详情 |
| POST /links | `{"knowledge_id":"k","target_id":"p","method":"创建组合索引"}` | Link，同一对只建一次 |
| GET /links?id=k | 任一端的 ID | Link 数组 |
| GET /suggestions?status=pending | 默认 pending，亦可 accepted、dismissed | Suggestion 数组，另含 knowledge 和 target 两个完整 Item |
| POST /suggestions/{id}/accept | `{}` | Suggestion，复制知识方法，创建双向可查询的 Link |
| POST /suggestions/{id}/dismiss | `{}` | Suggestion，不再推荐这一对 |

Link 形如 `{"link_id":"l","knowledge_id":"k","target_id":"p","method":"创建组合索引","suggestion_id":null,"created_at":"2026-01-01T00:00:00+00:00"}`。

Suggestion 形如 `{"suggestion_id":"a","knowledge_id":"k","target_id":"p","pair_key":"k:p","reason":"早先的「…」和后来的「…」…","status":"pending","created_at":"2026-01-01T00:00:00+00:00","decided_at":null}`。建议基于不同会话中较早的方法和较晚的目标，理由包含两段引文。重复同一决定幂等，反向决定返回 409。决定后刷新建议、统计和详情。
