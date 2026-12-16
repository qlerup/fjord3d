"""Exercise the actual MakerWorld routes and transport boundary without external logins."""

import io
import json
import sqlite3
import zipfile
from contextlib import closing
from urllib.error import HTTPError

import pytest
import trimesh

import app
import makerworld_client as mw
import slice_geometry

BASE = "/api/makerworld/"
AUTH = BASE + "connection"
HEADERS = {"Origin": "http://localhost", "X-Fjord3D-MakerWorld": "1"}
LOGIN = {"email": "qa@example.test", "password": "mock-pw-only"}
URL = "https://makerworld.com/en/models/123-test#profileId-22"
SIGNED = "https://makerworld.bblmw.com/qa/a%2Fb.3mf?attachment=1%2B2&sig=once%3D"
FOLDER = "users/pat/16-12-2026"
CHOICE = {"url": URL, "instance_id": 22, "folder_path": FOLDER}


class Reply(io.BytesIO):
    def __init__(self, value, length=None):
        data = json.dumps(value).encode() if isinstance(value, dict) else value
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}
        self.status = 200


class Provider:
    """Replace only HTTP. The app still has to build requests and parse responses."""

    def __init__(self, project):
        self.binary = project.read_bytes()
        self.requests = []
        self.login = {"accessToken": "mock-access-token", "expiresIn": 300}
        self.ticket = {"url": SIGNED}
        self.design = {
            "id": 123,
            "modelId": "QA1",
            "title": "Båd / skrog",
            "license": "CC-BY",
            "designCreator": {"name": "Lea", "uid": 1},
            "defaultInstanceId": 22,
            "instances": [
                {
                    "id": 11,
                    "title": "Første profil",
                    "profileId": 111,
                    "extention": {"modelInfo": {"plates": [{}, {}]}},
                }
            ],
        }
        self.listing = {
            "hits": [
                {"id": 11, "title": "Duplikat"},
                {"id": 22, "title": "Profil B", "profileId": 222, "creator": {"name": "Mo"}},
            ]
        }

    def open(self, req, timeout):
        self.requests.append(req)
        url = req.full_url
        if url == mw.LOGIN:
            return Reply(self.login)
        if url == mw.API + "/design-service/design/123?trafficSource=browse&visitHistory=false":
            return Reply(self.design)
        if url == mw.API + "/design-service/design/123/instances":
            return Reply(self.listing)
        if url == mw.API + "/design-service/instance/22/f3mf?type=download":
            if isinstance(self.ticket, int):
                raise HTTPError(url, self.ticket, "private provider message", {}, io.BytesIO())
            return Reply(self.ticket)
        if url == mw.API + "/iot-service/api/user/profile/222?model_id=QA1":
            return Reply({"url": SIGNED})
        if url == SIGNED:
            return Reply(self.binary)
        raise AssertionError("Unexpected provider endpoint")


@pytest.fixture
def provider(tmp_path, monkeypatch):
    file = tmp_path / "source.3mf"
    slice_geometry.painted_project(trimesh.creation.box(extents=[12, 12, 8]), {}, 1, file)
    service = Provider(file)
    monkeypatch.setattr(mw, "_transport", lambda cookies: service)
    return service


@pytest.fixture
def client(tmp_path, monkeypatch, provider):
    for attr, path in (
        ("DB_PATH", "lib.db"),
        ("INSTALL_STATE_PATH", "state.json"),
        ("UPLOAD_ROOT", "uploads"),
    ):
        monkeypatch.setattr(app, attr, tmp_path / path)
    monkeypatch.setattr(app, "enqueue_thumbnail", lambda _: None)
    app.init_db()
    with closing(app.get_conn()) as db, db:
        db.executemany(
            """INSERT INTO users (username,role,home_folder,password_hash,created_at)
               VALUES (?,?,?,'','2026-01-01')""",
            [("pat", "user", "users/pat"), ("sam", "admin", "users/sam")],
        )
        db.execute("INSERT INTO user_folder_access VALUES(1,?,'upload','2026-01-01')", (FOLDER,))
    for path in (FOLDER, "users/sam/16-12-2026", "users/pat/Project files/private"):
        app.folder_abs_path(path)[1].mkdir(parents=True)
    return browser(1)


def browser(user_id):
    c = app.app.test_client()
    with c.session_transaction() as session:
        session["_user_id"] = str(user_id)
    return c


def post(client, route="connection", data=None):
    return client.post(BASE + route, json=LOGIN if data is None else data, headers=HEADERS)


def test_preview_is_public_to_members_without_bambu_and_merges_profiles(client, provider):
    for suffix, chosen in [("", 22), ("#profileId-11", 11), ("?profileId=111", 11), ("#profileId-33", None)]:
        response = post(client, "preview", {"url": "https://www.makerworld.com/da/models/123-qa" + suffix})
        assert response.status_code == 200
        items = response.json["profiles"]
        assert [p["id"] for p in items] == [11, 22]
        assert [p["id"] for p in items if p["selected"]] == ([chosen] if chosen else [])
        assert items[0]["plate_count"] == 2 and items[1]["creator"] == "Mo"
        assert "profile_id" not in items[0]
    assert all(not req.get_header("Authorization") for req in provider.requests)
    assert post(client, "import", CHOICE).status_code == 409
    assert not client.get(AUTH).json["connected"]


def test_separate_email_verification_and_disconnect(client, provider):
    provider.login = {"loginType": "verifyCode"}
    start = post(client)
    assert start.json["method"] == "email" and not start.json["connected"]
    assert json.loads(provider.requests[0].data) == {"account": LOGIN["email"], "password": LOGIN["password"]}
    code = {"challenge": start.json["challenge"], "code": "017829"}
    assert post(browser(2), data=code).status_code == 409
    assert post(client, data={**code, "code": "1"}).status_code == 400
    assert len(provider.requests) == 1
    provider.login = {"accessToken": "test-token"}
    success = post(client, data=code)
    assert success.json == {"ok": True, "connected": True}
    assert json.loads(provider.requests[-1].data) == {"account": LOGIN["email"], "code": "017829"}
    assert post(client, data=code).status_code == 409
    assert client.get(AUTH).json["connected"] and not browser(2).get(AUTH).json["connected"]
    assert post(browser(2), "import", {**CHOICE, "folder_path": "users/sam"}).status_code == 409
    with client.session_transaction() as session:
        client_state = repr(dict(session)).encode()
    for secret in (b"test-token", b"mock-pw-only", b"qa@example.test", b"017829"):
        assert secret not in app.DB_PATH.read_bytes() + client_state + start.data + success.data
    assert client.delete(AUTH, json={}, headers=HEADERS).json["connected"] is False
    assert post(client, "import", CHOICE).status_code == 409
    with closing(app.get_conn()) as db:
        assert db.execute("SELECT secret FROM makerworld_accounts WHERE owner=1").fetchone()[0] is None


def test_totp_uses_server_side_challenge_and_new_session_cookie(client, provider, monkeypatch):
    provider.login = {"loginType": "tfa", "tfaKey": "mock-tfa-key"}
    start = post(client)
    assert start.json["method"] == "totp" and b"mock-tfa-key" not in start.data
    calls = []

    def transport(jar):
        class Bambu:
            def open(self, req, timeout):
                calls.append((jar, req))
                if req.full_url == mw.WEB + "/api/csrf":
                    return Reply({})
                if req.full_url == mw.WEB + "/api/sign-in/tfa":
                    return Reply({"accessToken": "totp-test"})
                raise AssertionError("Unexpected TOTP endpoint")

        return Bambu()

    monkeypatch.setattr(mw, "_transport", transport)
    monkeypatch.setattr(mw, "_cookie", lambda jar, name: "echo" if name == "bbl_csrf_token" else "")
    finish = post(client, data={"challenge": start.json["challenge"], "code": "012345"})
    assert finish.json["connected"] and b"totp-test" not in finish.data
    assert calls[0][0] is calls[1][0] and calls[0][0] is not None
    assert calls[1][1].get_header("X-bbl-csrf-token") == "echo"
    assert json.loads(calls[1][1].data) == {"tfaKey": "mock-tfa-key", "tfaCode": "012345"}


def test_login_rate_limit_and_expired_code(client, provider):
    provider.login = {"loginType": "verifyCode"}
    challenge = post(client).json["challenge"]
    with closing(app.get_conn()) as db, db:
        db.execute("UPDATE makerworld_accounts SET expires=0")
    assert post(client, data={"code": "012345", "challenge": challenge}).status_code == 409
    provider.login = {"error": "private provider message"}
    for _ in range(7):
        response = post(client)
        assert response.status_code == 400 and b"private provider" not in response.data
    assert post(client).status_code == 429
    assert len(provider.requests) == 8


def test_download_preserves_project_and_source_and_does_not_overwrite(client, provider):
    assert post(client).json["connected"]
    response = post(
        client, "import", {**CHOICE, "filename": "wrong.txt", "download_url": "https://example.test"}
    )
    assert response.status_code == 201, response.json
    item = response.json["item"]
    assert item["filename"] == "Båd skrog - 22.3mf"
    assert item["can_slice"] and not item["is_external_link"]
    assert item["folder_path"] == FOLDER and item["uploaded_by"] == "pat"
    assert item["model_link_url"] == "https://makerworld.com/en/models/123#profileId-22"
    assert item["external_payload"]["license"]["code"] == "CC-BY"
    assert item["external_payload"]["creator"] == "Lea"
    assert [p["title"] for p in item["external_payload"]["profiles"]] == ["Profil B"]
    assert client.get(item["download_url"]).data == provider.binary
    assert len(provider.requests) == 5
    assert provider.requests[-2].get_header("Authorization") == "Bearer mock-access-token"
    assert provider.requests[-1].full_url == SIGNED
    assert not any(
        req.get_header("Authorization") or req.get_header("Cookie")
        for req in provider.requests
        if req is not provider.requests[-2]
    )
    for secret in (b"mock-access-token", b"mock-pw-only", b"sig=once"):
        assert secret not in app.DB_PATH.read_bytes() + response.data
    provider.ticket = {}
    again = post(client, "import", CHOICE)
    assert again.status_code == 201
    assert again.json["item"]["filename"] == "Båd skrog - 22_1.3mf"
    assert client.get(item["download_url"]).data == provider.binary


def test_invalid_input_and_folder_scope_are_rejected_before_provider_access(client, provider):
    assert app.app.test_client().get(AUTH).status_code == 401
    for headers in (
        {},
        {**HEADERS, "Origin": "https://other.example"},
        {**HEADERS, "Sec-Fetch-Site": "cross-site"},
    ):
        assert client.post(AUTH, json=LOGIN, headers=headers).status_code == 403
    assert client.post(AUTH, json={"data": "a" * 9000}, headers=HEADERS).status_code == 413
    for url in (
        None,
        "/etc",
        123,
        "https://example.org/models/123",
        "https://makerworld.com@localhost/models/123",
        "https://makerworld.com/",
    ):
        assert post(client, "preview", {"url": url}).status_code == 400
    for folder in ("users/sam/16-12-2026", "users/pat", FOLDER + "/..", "users/pat/Project files/private"):
        assert post(client, "import", {**CHOICE, "folder_path": folder}).status_code == 403
    for value in (0, -1, True, 1.5, None, "22"):
        assert post(client, "import", {**CHOICE, "instance_id": value}).status_code == 400
    assert not provider.requests


def test_missing_profile_and_access_refusal_are_never_retried(client, provider):
    post(client)
    assert post(client, "import", {**CHOICE, "instance_id": 404}).json["reason"] == "missing"
    assert len(provider.requests) == 3
    for ticket, code in [(403, 403), (429, 429), ({"code": 403}, 403), ({"success": False}, 502), (401, 409)]:
        provider.ticket = ticket
        count = len(provider.requests)
        result = post(client, "import", CHOICE)
        assert result.status_code == code and b"private provider" not in result.data
        assert len(provider.requests) == count + 3
        assert client.get(AUTH).json["connected"] is (ticket != 401)
    assert post(client, "import", CHOICE).json["reason"] == "expired"


@pytest.mark.parametrize("event", ["revoked", "disconnect", "invalid", "db_failure"])
def test_failed_download_has_no_library_side_effects(event, client, provider, monkeypatch):
    post(client)
    original = mw.download

    def change(*args):
        original(*args)
        if event == "revoked":
            with closing(app.get_conn()) as db, db:
                db.execute("UPDATE user_folder_access SET permission='view'")
        if event == "disconnect":
            browser(1).delete(AUTH, json={}, headers=HEADERS)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("simulated failure")

    monkeypatch.setattr(mw, "download", change)
    if event == "invalid":
        provider.binary = b"<html>not a project</html>"
    if event == "db_failure":
        monkeypatch.setattr(app, "_insert_activity_log_conn", fail)
    answer = post(client, "import", CHOICE)
    assert answer.status_code == {"revoked": 403, "disconnect": 409, "invalid": 422, "db_failure": 500}[event]
    assert not list(app.folder_abs_path(FOLDER)[1].iterdir())
    with closing(app.get_conn()) as db:
        assert db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0


def test_invalid_download_urls_and_interrupted_transfers(provider, tmp_path, monkeypatch):
    for url in (
        "http://makerworld.bblmw.com/f",
        "https://example.com/f",
        "https://makerworld.com@localhost/f",
        "https://makerworld.bblmw.com:9999/f",
        "https://s3.amazonaws.com.example.org/f",
    ):
        provider.ticket = {"url": url}
        with pytest.raises(mw.MakerWorldError):
            mw.download({}, {"id": 22}, "local-test", tmp_path / "bad")
    assert len(provider.requests) == 5
    provider.ticket = {"url": SIGNED}
    monkeypatch.setattr(mw, "MAX_DOWNLOAD", len(provider.binary) - 1)
    with pytest.raises(mw.MakerWorldError, match="512 MB"):
        mw.download({}, {"id": 22}, "local-test", tmp_path / "big")
    monkeypatch.setattr(mw, "MAX_DOWNLOAD", len(provider.binary) + 10)
    original = provider.open
    monkeypatch.setattr(
        provider,
        "open",
        lambda req, timeout: (
            Reply(provider.binary, len(provider.binary) + 1)
            if req.full_url == SIGNED
            else original(req, timeout)
        ),
    )
    with pytest.raises(mw.MakerWorldError, match="afbrudt"):
        mw.download({}, {"id": 22}, "local-test", tmp_path / "cut")


def test_reject_unsafe_or_unusable_projects(tmp_path, provider):
    target = tmp_path / "test.3mf"
    with zipfile.ZipFile(io.BytesIO(provider.binary)) as archive:
        original = archive.read("3D/3dmodel.model")
    for extra, model in [
        ("../bad", original),
        ("C:/bad", original),
        ("Metadata/plate_1.gcode", original),
        ("safe", "<!DOCTYPE model><model/>"),
        ("safe", "<model><item objectid='1'/></model>"),
        ("safe", "<model><resources/><build><item objectid='3'/></build></model>"),
        ("safe", "<html></html>"),
    ]:
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("3D/3dmodel.model", model)
            archive.writestr(extra, b"")
        with pytest.raises(mw.MakerWorldError, match="3MF"):
            mw.validate_project(target)
