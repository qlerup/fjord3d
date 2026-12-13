"""Unread uploads belong to the current admin, including pages not yet loaded."""
from contextlib import closing

import pytest

import app


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DB_PATH", tmp_path / "library.db")
    monkeypatch.setattr(app, "INSTALL_STATE_PATH", tmp_path / "install.json")
    app.init_db()
    with closing(app.get_conn()) as conn:
        conn.executemany(
            """INSERT INTO users (username, role, home_folder, password_hash, created_at)
               VALUES (?, ?, ?, '', '2026-01-01')""",
            [("Søren", "admin", "users/a"), ("line", "admin", "users/b"), ("kim", "user", "users/c")],
        )
        conn.executemany(
            """INSERT INTO files (folder_path, rel_path, filename, uploaded_by, uploaded_at)
               VALUES (?, ?, 'model.stl', ?, '2026-01-01')""",
            [("users/c/day", f"users/c/day/{n}.stl", "kim") for n in range(808)]
            + [("users/a", "users/a/own.stl", " SØREN "),
               ("users/c/Project files/job", "users/c/Project files/job/private.stl", "kim")],
        )
        conn.commit()

    def client(user_id):
        browser = app.app.test_client()
        with browser.session_transaction() as session:
            session["_user_id"] = str(user_id)
        return browser

    return client


def test_mark_all_across_pages_keeps_new_arrivals_and_other_admins_unread(library):
    admin, other = library(1), library(2)
    summary = admin.get("/api/files/unseen-summary?limit=24").get_json()
    assert len(summary["items"]) == 24 and summary["has_more"]
    assert summary["total"] == 808
    assert admin.get("/api/folders").json["unseen_counts"]["users/c"] == 808
    before = other.get("/api/files/unseen-summary").json["total"]
    assert before == 809

    # A late upload with an old timestamp must survive the click and any retry.
    with closing(app.get_conn()) as conn:
        conn.execute("""INSERT INTO files (folder_path, rel_path, filename, uploaded_by, uploaded_at)
                        VALUES ('users/c', 'users/c/late.stl', 'late.stl', 'kim', '2025-01-01')""")
        conn.commit()

    body = {"through_id": summary["through_id"]}
    assert admin.post("/api/files/seen-all", json=body).json["seen_count"] == 808
    assert admin.post("/api/files/seen-all", json=body).json["seen_count"] == 0
    remaining = admin.get("/api/files/unseen-summary").json
    assert remaining["total"] == 1 and remaining["items"][0]["filename"] == "late.stl"
    assert admin.get("/api/folders").json["unseen_counts"] == {"users": 1, "users/c": 1}
    assert other.get("/api/files/unseen-summary").json["total"] == before + 1
    with closing(app.get_conn()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_file_seen").fetchone()[0] == 808


def test_mark_all_requires_admin_and_valid_snapshot(library):
    url = "/api/files/seen-all"
    assert app.app.test_client().post(url, json={"through_id": 1}).status_code == 401
    assert library(3).post(url, json={"through_id": 1}).status_code == 403
    admin = library(1)
    for invalid in [None, True, 0, -1, 2**63, 1.5, "1"]:
        assert admin.post(url, json={"through_id": invalid}).status_code == 400
    assert admin.get("/api/files/unseen-summary").json["total"] == 808
