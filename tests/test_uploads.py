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


def test_file_lists_are_scoped_and_recents_opt_in(library, monkeypatch):
    admin = library(1)
    monkeypatch.setattr(app, "enqueue_thumbnail", lambda _: None)
    assert admin.get("/api/files").json["items"] == []
    assert admin.get("/api/files?folder=users").json["items"] == []
    assert admin.get("/api/files?folder=users/c").json["items"] == []
    assert len(admin.get("/api/files?folder=users/a").json["items"]) == 1
    recent = admin.get("/api/files?folder=users&recent=1").json
    assert recent["recent"] and 0 < len(recent["items"]) <= 24
    count = admin.get("/api/files/unseen-summary?count_only=1").json
    assert count["total"] == 808 and not count["items"] and count["has_more"]


def test_status_only_includes_requested_visible_files(library, monkeypatch):
    admin = library(1)
    status = "/api/files/status"
    ids = [1, 2, 809, 810]
    def no_enqueue(*args):
        pytest.fail("A status check must not enqueue new work")
    monkeypatch.setattr(app, "enqueue_thumbnail", no_enqueue)
    data = admin.post(status, json=dict(folder="users/c/day", file_ids=ids)).json
    assert {item["id"] for item in data["items"]} == {1, 2}
    assert all("filename" not in item and "payload" not in item for item in data["items"])
    assert library(3).post(status, json=dict(file_ids=[809, 810])).json["items"] == []
    assert app.app.test_client().post(status, json=dict(file_ids=ids)).status_code == 401
    for invalid in [None, [True], [2**63], list(range(1, 202))]:
        assert admin.post(status, json=dict(file_ids=invalid)).status_code == 400


def test_share_thumbnails_keep_share_filters(library, monkeypatch):
    client = app.app.test_client()
    share = {"id": 9, "file_ids_json": "[1,2,809,810]", "printed_only": 1}
    monkeypatch.setattr(app, "share_access", lambda *a, **k: (share, None, ["users/c"]))
    with closing(app.get_conn()) as conn:
        conn.execute("UPDATE files SET printed=1 WHERE id IN (1,3,809,810)")
        conn.commit()
    result = client.post("/api/share/example/thumbnails", json=dict(file_ids=[1, 2, 3, 809, 810]))
    assert result.json["items"] == [dict(id=1, thumb_url="", thumb_status="none", thumb_error="")]


def test_turntables_respect_library_and_share_permissions(library, tmp_path, monkeypatch):
    import gzip
    import struct

    from PIL import Image

    monkeypatch.setattr(app, "THUMBS_DIR", tmp_path)
    monkeypatch.setattr(app, "touch_share_used", lambda *a: None)
    img = tmp_path / "809.png"
    Image.new("RGB",(80,80),"orange").save(img)
    app.thumbnail_mesh.write_turntable(img,[[[0,0,0],[1,0,0],[0,1,0]]])
    with closing(app.get_conn()) as conn, conn:
        conn.execute("UPDATE files SET thumb_rel='809.png', thumb_status='ready', ext='.stl' WHERE id=809")
    api = "/api/files/809/thumb?turntable=1"
    public = app.app.test_client()
    assert public.get(api).status_code == 401
    assert library(3).get(api).status_code == 403
    with library(1).get(api) as r:
        assert r.status_code == 200 and r.headers["Content-Encoding"] == "gzip"
        assert r.headers["Cache-Control"] == "private, no-cache"
        assert gzip.decompress(r.data) == struct.pack("<9f",0,0,0,1,0,0,0,1,0)
        etag=r.headers["ETag"]
    assert library(1).get(api, headers={"If-None-Match":etag}).status_code==304
    shared = "/api/share/example/file/809/thumb?turntable=1"
    share={"id":9, "file_ids_json":"[1,2]", "printed_only":0}
    monkeypatch.setattr(app, "share_access", lambda *a, **k:(share,None,["users/a"]))
    assert public.get(shared).status_code==403
    share["file_ids_json"]="[809]"
    with public.get(shared) as r:
        assert r.status_code == 200 and len(gzip.decompress(r.data))==36
    app.thumbnail_mesh.turntable_path(img).unlink()
    assert library(1).get(api).status_code==204
    assert public.get(shared).status_code==204
    app.thumbnail_mesh.write_turntable(img,[[[0,0,0],[1,0,0],[0,1,0]]])
    app._safe_remove_thumbnail("809.png")
    assert not img.exists() and not app.thumbnail_mesh.turntable_path(img).exists()


def test_rebuild_is_not_limited_to_first_two_thousand(library, monkeypatch):
    enqueued=[]
    monkeypatch.setattr(app, "_start_thumbnail_worker_if_needed", lambda: None)
    monkeypatch.setattr(app, "enqueue_thumbnail", enqueued.append)
    with closing(app.get_conn()) as conn, conn:
        conn.executemany("""INSERT INTO files (folder_path, rel_path, filename, ext, thumb_status, uploaded_by, uploaded_at)
              VALUES ('users/c', ?, 'example.stl', '.stl', 'queued', 'kim', '2026-01-02')""",
             [(f"users/c/{i}.stl",) for i in range(2011)])
    app._bootstrap_thumbnail_queue()
    assert len(set(enqueued)) == 2011


def test_preview_model_uses_the_same_permissions_as_the_file(library, monkeypatch, tmp_path):
    preview = tmp_path / "model.glb"
    preview.write_bytes(b"glTF")
    generated = []

    def export(row):
        generated.append(row["id"])
        return preview

    monkeypatch.setattr(app, "_ensure_preview_glb_for_row", export)
    path = "/api/file/809/preview_model"
    assert app.app.test_client().get(path).status_code == 401
    assert library(3).get(path).status_code == 403
    assert generated == []
    with library(1).get(path) as response:
        assert response.status_code == 200 and response.data == b"glTF"
    assert generated == [809]


@pytest.mark.parametrize("old_version", ["9", "10", "11"])
def test_preview_migration_queues_all_model_types_just_once(library, old_version):
    app.set_setting("thumb_render_style_version", old_version)
    with closing(app.get_conn()) as conn:
        conn.execute("UPDATE files SET ext='.3mf',thumb_status='ready',thumb_rel='old.png' WHERE id IN (1,2,3)")
        conn.execute("UPDATE files SET ext='.stl' WHERE id=2")
        conn.execute("UPDATE files SET thumb_status='cancelled' WHERE id=3")
        conn.commit()
        app.migrate_thumbnail_render_style_if_needed()
        assert [tuple(row) for row in conn.execute(
            "SELECT thumb_status,thumb_rel FROM files WHERE id IN (1,2,3) ORDER BY id"
        )] == [("queued", "old.png"), ("queued", "old.png"), ("cancelled", "old.png")]
        conn.execute("UPDATE files SET thumb_status='ready' WHERE id=1")
        conn.commit()
        app.migrate_thumbnail_render_style_if_needed()
        assert conn.execute("SELECT thumb_status FROM files WHERE id=1").fetchone()[0] == "ready"


def test_preview_migration_preserves_already_rendered_turntables(library, tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.setattr(app, "THUMBS_DIR", tmp_path)
    app.set_setting("thumb_render_style_version", "10")
    Image.new("RGBA", (128, 128)).save(tmp_path / "empty.png")
    Image.new("RGBA", (128, 128), "#428fbf").save(tmp_path / "visible.png")
    app.thumbnail_mesh.write_turntable(tmp_path / "visible.png", [[[0,0,0],[1,0,0],[0,1,0]]])
    with closing(app.get_conn()) as conn:
        conn.executemany("UPDATE files SET ext='.3mf',thumb_status='ready',thumb_rel=? WHERE id=?",
                         [("empty.png", 1), ("visible.png", 2), ("missing.png", 3)])
        conn.commit()
        app.migrate_thumbnail_render_style_if_needed()
        assert [tuple(row) for row in conn.execute(
            "SELECT thumb_status,thumb_rel FROM files WHERE id IN (1,2,3) ORDER BY id"
        )] == [("queued", "empty.png"), ("ready", "visible.png"), ("queued", "missing.png")]
    assert app.get_setting("thumb_render_style_version") == app.THUMB_RENDER_STYLE_VERSION


def test_uploaded_model_is_captured_at_full_size_without_a_second_render(library, monkeypatch):
    captured = []

    def capture(row):
        captured.append(row["id"])
        return "809.png", ""

    monkeypatch.setattr(app, "_generate_thumbnail_file", capture)
    with closing(app.get_conn()) as conn:
        conn.execute("UPDATE files SET ext='.stl',thumb_status='queued' WHERE id=809")
        conn.commit()
        app._process_thumbnail_for_file_id(809)
        row = conn.execute("SELECT thumb_rel,thumb_status FROM files WHERE id=809").fetchone()
        assert tuple(row) == ("809.png", "ready")
    assert captured == [809]
