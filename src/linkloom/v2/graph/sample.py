"""「试用示例」: two made-up conversations, imported through the normal import path.

The sample lives in its own SQLite file next to the personal database
(``<db>.dreamtapir-sample.db``). Nothing here ever opens the personal database.
The suggestions people see are computed from this text like from any other import;
none of them is written down here.
"""

import json
from typing import Any

from .importer import import_upload

SUFFIX = ".dreamtapir-sample.db"
MODE_PERSONAL = "personal"
MODE_SAMPLE = "sample"


def sample_db_path(personal_db: str) -> str:
    return personal_db + SUFFIX


def is_sample_db(path: str) -> bool:
    return path.endswith(SUFFIX)


def _chatgpt_conversation() -> list[dict[str, Any]]:
    turns = [
        ("user", "我在做一个叫梦境花园的小游戏，主角是食梦貘。现在想让食梦貘的走路动画更自然一点，现在看起来像在地上滑。"),
        ("assistant", "可以先观察一下，是脚步落地的时机不对，还是身体的起伏太平。"),
        ("user", "想给花朵加一点随风摇摆的粒子效果，晚上再试试。"),
        ("user", "第一关的场景搭建已经完成了，下一步是做背景音乐。"),
    ]
    mapping: dict[str, Any] = {"root": {"id": "root", "parent": None, "children": ["m1"], "message": None}}
    for index, (role, text) in enumerate(turns, 1):
        mapping[f"m{index}"] = {
            "id": f"m{index}",
            "parent": "root" if index == 1 else f"m{index - 1}",
            "children": [f"m{index + 1}"] if index < len(turns) else [],
            "message": {
                "id": f"garden-msg-{index}",
                "author": {"role": role},
                "create_time": 1772355600 + index * 600,
                "content": {"content_type": "text", "parts": [text]},
            },
        }
    return [
        {
            "title": "梦境花园",
            "conversation_id": "sample-garden",
            "create_time": 1772355600,
            "current_node": f"m{len(turns)}",
            "mapping": mapping,
        }
    ]


def _claude_conversation() -> list[dict[str, Any]]:
    turns = [
        ("human", "小鼠在办公室瓷砖地面上走路老是打滑，走路动画看起来很假，有什么办法吗？"),
        ("assistant", "我试过用防滑的脚步插值：落脚的一瞬间把脚底的速度归零，走路动画就不会打滑了，很有效。"),
        ("human", "想做一个小鼠下班打卡的小彩蛋。"),
        ("human", "第一章的剧情大纲写完了。"),
    ]
    return [
        {
            "uuid": "sample-mouse",
            "name": "小鼠职场记",
            "created_at": "2026-03-05T09:00:00Z",
            "chat_messages": [
                {
                    "uuid": f"mouse-msg-{index}",
                    "sender": sender,
                    "text": text,
                    "created_at": f"2026-03-05T09:{index:02d}:00Z",
                }
                for index, (sender, text) in enumerate(turns, 1)
            ],
        }
    ]


FILES = (
    ("梦境花园-ChatGPT导出示例.json", _chatgpt_conversation),
    ("小鼠职场记-Claude导出示例.json", _claude_conversation),
)


def load_sample(sample_db: str) -> dict[str, Any]:
    """Import both sample files into ``sample_db`` (idempotent)."""
    reports = [
        import_upload(sample_db, {"filename": name, "content": json.dumps(build(), ensure_ascii=False)})
        for name, build in FILES
    ]
    return {
        "files": reports,
        "episodes_created": sum(r["episodes_created"] for r in reports),
        "episodes_existing": sum(r["episodes_existing"] for r in reports),
    }
