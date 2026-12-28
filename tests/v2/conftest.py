from contextlib import closing

import pytest

from linkloom.v2.store import connect, init_db, register_project


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKLOOM_V2_DB", str(tmp_path / "nested" / "test.db"))
    with closing(connect()) as conn:
        init_db(conn)
        for project in ("a", "b"):
            register_project(conn, project)
        yield conn
