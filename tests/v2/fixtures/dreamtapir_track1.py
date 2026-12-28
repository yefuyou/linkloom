"""Track 1 product data for tests and scripts: two grounded conversations plus a fake model."""

import json

from linkloom.v2.inference import FakeRunner

METHOD = "Use sourdough starter and fold the dough"
GOAL = "I want a sourdough bakery"


def conversation_files(method: str = METHOD, goal: str = GOAL) -> dict:
    """Two conversation files (an older session with a method, a newer one with a goal)."""
    def one(sid, role, text, stamp):
        data = [{"id": sid, "title": f"会话 {sid}", "messages": [{"role": role, "content": text, "create_time": stamp}]}]
        return {"filename": f"{sid}.json", "content": json.dumps(data)}

    return {"files": [one("old", "assistant", method, 100), one("new", "user", goal, 200)]}


class GroundedRunner(FakeRunner):
    """Returns exactly what the sessions say: the old session's quote as knowledge, the new one's as a project."""

    def run(self, prompt, **kwargs):
        sessions = json.loads(prompt.split("Sessions grouped by session_id:\n")[1])

        def entry(ep):
            return {"evidence": [{"episode_id": ep["episode_id"], "quote": ep["content"]}]}

        data = {"knowledge": [entry(sessions["old"][0])], "projects": [entry(sessions["new"][0])], "ideas": []}
        return FakeRunner([data]).run(prompt)
