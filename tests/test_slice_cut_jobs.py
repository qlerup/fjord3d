"""Geometry jobs are scoped to a user and a source version across browser sessions."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
import trimesh
from flask import Flask
from flask_login import LoginManager, UserMixin, login_user

import slice_cut_jobs as jobs


class Admin(UserMixin):
    is_admin = True

    def __init__(self, uid):
        self.id = int(uid)


@pytest.fixture()
def service(tmp_path, monkeypatch):
    flask = Flask(__name__)
    flask.config.update(TESTING=True, SECRET_KEY="ephemeral-test")
    manager = LoginManager(flask)
    manager.user_loader(Admin)
    file = tmp_path / "source.stl"
    trimesh.creation.box(extents=[48, 36, 16]).export(file)

    def connect():
        db = sqlite3.connect(tmp_path / "db")
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db, db:
        db.executescript("""
            CREATE TABLE files (id INTEGER PRIMARY KEY, rel_path TEXT, uploaded_at TEXT);
            INSERT INTO files VALUES (1, 'source.stl', 'today');
            CREATE TABLE users (id INTEGER PRIMARY KEY);
            INSERT INTO users VALUES (1),(2);
        """)
        jobs.init(db)
        row = db.execute("SELECT * FROM files").fetchone()
    host = SimpleNamespace(
        app=flask,
        DB_PATH=tmp_path / "db",
        get_conn=connect,
        get_user_by_id=Admin,
        user_can_access_file=lambda *_: True,
        file_disk_path=lambda _: file,
    )
    queue = jobs.register(host)
    monkeypatch.setattr(queue, "start", lambda: None)
    client = flask.test_client()

    @flask.get("/login/<int:uid>")
    def login(uid):
        login_user(Admin(uid))
        return "ok"

    @flask.post("/submit")
    def submit():
        return queue.submit(row, file, {"action": "inspect"})

    @flask.post("/preview")
    def preview():
        return queue.submit(row, file, {"action": "preview", "size": [24, 24, 24], "bed": [240] * 3})

    client.get("/login/1")
    return client, queue, file


def request(client):
    res = client.post("/submit")
    assert res.status_code == 202
    return "/api/files/1/cut-jobs/" + res.json["job_id"]


def test_preview_is_reused_only_for_the_same_planner(service, monkeypatch):
    client, queue, _ = service
    old = client.post("/preview").json["job_id"]
    assert client.post("/preview").json["job_id"] == old
    queue.drain()
    assert client.get("/api/files/1/cut-jobs/" + old).json["state"] == "ready"
    assert client.post("/preview").json["job_id"] == old
    monkeypatch.setattr(jobs, "PREVIEW_VERSION", jobs.PREVIEW_VERSION + 1)
    assert client.post("/preview").json["job_id"] != old


def test_resume_cache_and_ownership(service):
    client, queue, file = service
    url = request(client)
    assert request(client) == url
    assert client.get(url).json["position"] == 1
    client.get("/login/2")
    assert client.get(url).status_code == client.post(url + "/cancel").status_code == 404
    client.get("/login/1")
    queue.drain()
    result = client.get(url).json
    assert result["state"] == "ready" and result["inspection"]["triangles"] == 12
    assert client.post(url + "/cancel").json == result
    assert request(client) == url
    file.write_bytes(file.read_bytes() + b" ")
    assert client.get(url).status_code == 409
    assert request(client) != url
    assert not list(queue.scratch.iterdir())


def test_stop_before_and_during_job(service, monkeypatch):
    client, queue, file = service
    url = request(client)
    assert client.post(url + "/cancel").json["state"] == "canceled"
    running = request(client)
    assert running != url

    def stop(source, options, directory, tick, *, publication):
        assert publication is None
        assert source == file
        (directory / "partial").write_bytes(b"partial")
        tick({"percent": 12})
        assert client.get(running).json["percent"] == 12
        assert client.post(running + "/cancel").json["state"] == "canceled"
        tick({"percent": 18})
        pytest.fail("worker kept running")

    monkeypatch.setattr(jobs, "run", stop)
    queue.drain()
    assert client.get(running).json["state"] == client.get(url).json["state"] == "canceled"
    assert not list(queue.scratch.iterdir())


def test_recover_crash_and_deny_revoked_access(service):
    client, queue, _ = service
    url = request(client)
    with closing(queue.host.get_conn()) as db, db:
        db.execute("UPDATE cut_jobs SET state='running'")
    orphan = queue.scratch / "job-orphan"
    orphan.mkdir(parents=True)
    (orphan / "partial").touch()
    queue.drain()
    assert client.get(url).json["error"] == jobs.INTERRUPTED and not orphan.exists()
    second = request(client)
    queue.host.user_can_access_file = lambda *_: False
    queue.drain()
    assert client.get(second).status_code == 409
    queue.host.user_can_access_file = lambda *_: True
    assert client.get(second).json["state"] == "error"
    with queue.exclusive():
        other = jobs.CutQueue(queue.host)
        with pytest.raises(BlockingIOError), other.exclusive(block=False):
            pytest.fail("a second worker got the lock")
