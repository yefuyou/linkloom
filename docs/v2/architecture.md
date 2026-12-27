# v2 项目记忆存储

`src/linkloom/v2/` 中的 `models.py` 定义输入和快照元数据，`schema.py` 按 SQLite
`user_version` 初始化表与约束，`store.py` 管理连接和事务。命令模块导入时调用
`cli.register_command(name, handler)`，由 `dispatch(name, argv)` 传入参数列表并返回退出码。
离线测试位于 `tests/v2/`，旧模块副本见 `legacy/README.md`。

数据库默认位于 `~/.linkloom/v2/memory.db`，可用 `LINKLOOM_V2_DB` 覆盖。
每个线程单独连接，启用 WAL、外键与 5 秒忙等待。先调用 `init_db`，再用
`register_project` 注册已获授权的项目。缺少项目的事件进入未授权的待归类区。显式指定未注册、未授权或已清除的普通项目会触发 `PermissionError`。

- **L2** 只追加调用方已脱敏的事件。稳定事件 ID 在项目、来源和会话内去重。
  无 ID 时提交文件世代、记录位置和脱敏正文哈希。缺少位置时应复用同一
  `episode_id` 重试。写锁内分配项目独立的 `ingest_seq`。
- **L1** 用 `(project_id, snapshot_id, node_id)` 标识节点版本。边、证据和 L0
  通过复合外键引用同一项目和快照的节点，证据另按项目关联 L2。
  `valid_from/valid_to` 表示事实有效区间，未知生效时间保留为空，`recorded_at` 表示系统获知时间。
  `pin_scope` 默认为 `none`。`l1` 防止自动覆盖，`l0` 还要求在 L0 置顶。
  `in_l0` 独立记录当前是否进入 L0。
- **L0** 保存按位置排列的画像、活跃状态和主题目录。预算为 2000 tokens，
  其中置顶最多占 1400。发布方负责校验预算、可信度与 Pin。

`create_snapshot` 接收完整状态，在 `BEGIN IMMEDIATE` 内按预期父版本切换
`project_watermarks.head_snapshot_id`，同时写入变更日志、消费水位并替换该项目的
FTS5 trigram 索引。按 Unicode 码点计数，至少三个码点使用 MATCH，
一至两个码点用 LIKE 匹配子串，转义反斜杠、百分号和下划线。两条路径只检索授权项目的 HEAD。
外层批量写入也应使用 `BEGIN IMMEDIATE`，内部调用通过保存点隔离失败。

普通发布不能降低消费水位。回滚时传入目标状态和 ROLLBACK 日志，生成新版本并保留消费水位。
整理模块负责写入 `suppressed_evidence` 墓碑并管理 `dream_runs` 租约。
用户确认并停止任务后，`purge_project` 撤销访问并清空项目数据，保留已清除的项目标记。
历史快照无法恢复已清除内容。源日志、外部备份和磁盘级擦除不在此操作范围内。
