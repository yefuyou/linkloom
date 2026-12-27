# v1 会议功能归档

v2 面向个人编程会话，采用按项目发布快照、事后核对和回滚的流程。会议待办抽取、逐条人工审批与会议术语表不再定义 v2 的写入流程。

`archive/` 按仓库原路径保存以下六个 Python 文件的冻结副本。归档时与主线原件逐字节一致，保留原有 lint 问题，不随主线更新。运行时仍使用主线原件。下表路径相对 `src/linkloom/`。

| 归档候选 | 仍在使用它的主线模块 |
| --- | --- |
| `semantic_ingestion/meeting_tasks_v2.py`、`semantic_ingestion/meeting_tasks_v3.py` | `semantic_ingestion/task_extraction.py` |
| `ui/meeting_task_review.py` | `ui/product.py` |
| `ui/task_review.py` | `ui/server.py` |
| `ui/feedback_memory.py` | `ui/unified_ask.py` |
| `memory/tier2.py` 中的 Glossary 路径（完整文件留档） | `memory/__init__.py` |

`tasks/` 的会议相关部分也是候选，仍由 `ui/task_api.py`、`temporal_graph/projection.py` 和 `temporal_graph/store.py` 等模块使用，本次未复制该包。

现在移动原件会破坏主线导入和测试。实际迁移留给专门的清理变更，届时一并处理调用方和测试依赖。旧检索基线 `indexing/` 与 `retrieval_v2/` 保持原位。
