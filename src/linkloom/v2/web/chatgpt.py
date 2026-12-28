"""Pure export decoding shared with cold start."""

from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass
class Message:
    session: str
    title: str
    role: str
    text: str
    date: str | None
    key: str


def _nodes(mapping, current_node=None):
    path = []
    seen = set()
    key = current_node
    while isinstance(key, str) and key in mapping and key not in seen:
        seen.add(key)
        path.append(key)
        key = mapping[key].get("parent")
        if key is None:
            path.reverse()
            break
    else:
        # Missing, broken or cyclic ancestry: follow the latest branch from a root.
        path.clear()
        seen.clear()
        key = next((k for k, n in mapping.items() if n.get("parent") is None), None)
        while isinstance(key, str) and key in mapping and key not in seen:
            seen.add(key)
            path.append(key)
            children = mapping[key].get("children")
            if not children:
                break
            key = children[-1]

    for key in path:
        node = mapping[key]
        if node.get("message"):
            yield key, node["message"]


def messages(data, filename="export"):
    if not isinstance(data, list):
        raise TypeError("需要 JSON 数组")
    if data and "role" in data[0]:
        data = [{"messages": data}]
    for i, c in enumerate(data):
        session = str(c.get("conversation_id") or c.get("id") or f"{filename}#{i}")
        rows = (
            _nodes(c["mapping"], c.get("current_node"))
            if "mapping" in c
            else enumerate(c.get("messages", []))
        )
        for key, m in rows:
            role = (m.get("author") or {}).get("role") or m.get("role")
            content = m.get("content")
            if isinstance(content, dict):
                content = "\n".join(
                    p for p in content.get("parts", []) if isinstance(p, str)
                )
            if (
                role not in ("user", "assistant")
                or not isinstance(content, str)
                or not content.strip()
            ):
                continue
            stamp = m.get(
                "create_time",
                m.get("timestamp", m.get("occurred_at", c.get("create_time"))),
            )
            if isinstance(stamp, (float, int)):
                stamp = datetime.fromtimestamp(stamp, UTC).isoformat()
            yield Message(
                session,
                str(c.get("title") or filename),
                role,
                content.strip(),
                stamp if isinstance(stamp, str) else None,
                str(m.get("id") or key),
            )
