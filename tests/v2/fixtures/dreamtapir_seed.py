"""Three projects in the real store: two authorized, one revoked, with shared themes."""

from sqlite3 import Connection

from linkloom.v2 import store
from linkloom.v2.models import ChangelogEntry, Edge, Episode, Node

GARDEN, MOUSE, SECRET = "dream-garden", "mouse-office", "secret-lab"
T1, T2, T3 = "2026-03-01T09:00:00+00:00", "2026-03-05T09:00:00+00:00", "2026-03-09T09:00:00+00:00"

GARDEN_QUOTE = "我试过了，角色动画的缓动用 ease-out 最自然，起步快落地慢，看起来更有重量感。"
MOUSE_QUOTE = "小鼠主角的角色动画太生硬了，走路和跳跃都需要缓动。"
SECRET_TEXT = "绝密：秘密项目的角色动画缓动参数是 0.42"


def _episode(pid: str, eid: str, session: str, content: str, at: str, n: int) -> Episode:
    return Episode(
        pid,
        "codex",
        content,
        episode_id=eid,
        session_id=session,
        actor="user",
        event_id=eid,
        occurred_at=at,
        recorded_at=at,
        record_offset=n,
    )


def _publish(db: Connection, pid: str, nodes: list[Node], edges=()) -> None:
    store.create_snapshot(
        db,
        pid,
        None,
        "dream",
        nodes,
        list(edges),
        [],
        [ChangelogEntry("ADD", n.node_id) for n in nodes],
    )


def seed(db: Connection) -> dict[str, str]:
    """Populate an initialized database; returns useful node ids."""
    store.register_project(db, GARDEN, "梦境花园")
    store.register_project(db, MOUSE, "小鼠职场记")
    store.register_project(db, SECRET, "秘密项目")
    rows = [
        (GARDEN, "g-e1", "session-garden-1", GARDEN_QUOTE, T1),
        (GARDEN, "g-e2", "session-garden-2", "想给花朵加一点随风摇摆的粒子效果。", T2),
        (GARDEN, "g-e3", "session-garden-2", "第一关的场景搭建已经完成。", T2),
        (MOUSE, "m-e1", "session-mouse-1", MOUSE_QUOTE, T3),
        (MOUSE, "m-e2", "session-mouse-1", "想让小鼠下班时有个打卡的小动作。", T3),
        (MOUSE, "m-e3", "session-mouse-2", "第一章的剧情大纲写完了，参考了梦境花园的做法。", T3),
        (SECRET, "s-e1", "session-secret-1", SECRET_TEXT, T3),
    ]
    for n, (pid, eid, session, content, at) in enumerate(rows, 1):
        store.append_episode(db, _episode(pid, eid, session, content, at, n))
    _publish(
        db,
        GARDEN,
        [
            Node(
                "g1",
                "角色动画的缓动要用 ease-out，起步快落地慢，更有重量感",
                kind="code_decision",
                epistemic_status="confirmed_decision",
                subject="角色动画",
                recorded_at=T1,
                valid_from=T1,
                episode_ids=("g-e1",),
            ),
            Node(
                "g2",
                "给花朵加上随风摇摆的粒子效果",
                kind="idea",
                epistemic_status="idea",
                subject="花朵粒子",
                recorded_at=T2,
                episode_ids=("g-e2",),
            ),
            Node(
                "g3",
                "第一关的场景搭建已经完成",
                kind="project_state",
                subject="进度",
                recorded_at=T2,
                episode_ids=("g-e3",),
            ),
            Node("g-old", "旧的角色动画方案", status="superseded", superseded_by="g1", recorded_at=T1),
        ],
        [Edge("g2", "g1", "related", "edge-g", T2)],
    )
    _publish(
        db,
        MOUSE,
        [
            Node(
                "m1",
                "小鼠主角的角色动画太生硬，走路和跳跃都需要缓动",
                kind="fact",
                epistemic_status="unverified",
                subject="角色动画",
                recorded_at=T3,
                episode_ids=("m-e1",),
            ),
            Node(
                "m2",
                "下班时给小鼠加一个打卡的小动作",
                kind="idea",
                epistemic_status="idea",
                subject="彩蛋",
                recorded_at=T3,
                episode_ids=("m-e2",),
            ),
            Node(
                "m3",
                "第一章的剧情大纲已经完成，参考了梦境花园的做法",
                kind="project_state",
                subject="进度",
                recorded_at=T3,
                episode_ids=("m-e3",),
            ),
        ],
    )
    _publish(
        db,
        SECRET,
        [
            Node(
                "s1",
                SECRET_TEXT,
                kind="fact",
                subject="角色动画",
                recorded_at=T3,
                episode_ids=("s-e1",),
            )
        ],
    )
    db.execute("UPDATE projects SET authorized=0 WHERE project_id=?", (SECRET,))
    db.execute(
        """INSERT INTO dream_runs(dream_run_id,project_id,started_at,finished_at,status,runner)
           VALUES('run-1',?,?,?,'succeeded','fake')""",
        (GARDEN, T2, T2),
    )
    return {"garden": "g1", "mouse": "m1"}
