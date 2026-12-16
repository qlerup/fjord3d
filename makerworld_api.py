"""Import a single, chosen MakerWorld 3MF under the signed-in user's permissions."""

import base64
import hmac
import json
import re
import secrets
import shutil
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, jsonify, request
from flask_login import current_user, login_required

import makerworld_client as cloud
from makerworld_client import MakerWorldError

_slots = threading.BoundedSemaphore(2)
CODE_EXPIRED = "Bekræftelsen er udløbet. Log ind hos Bambu Lab igen."


def init(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS makerworld_accounts (
            owner INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            generation TEXT NOT NULL DEFAULT '',
            secret BLOB, expires INTEGER NOT NULL DEFAULT 0,
            window_start INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0
        )
    """)


def _cipher(host, owner):
    # Reuse the installation's key material, with a different context for
    # every account. This is independent of the legacy global admin password.
    seed = host.MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY or current_app.secret_key
    key = hmac.digest(str(seed).encode(), f"Fjord3D MakerWorld v1 {owner}".encode(), "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


def _read(host, db, owner):
    row = db.execute(
        "SELECT generation,secret,expires FROM makerworld_accounts WHERE owner=?", (owner,)
    ).fetchone()
    if row and row["secret"] and row["expires"] > time.time():
        try:
            data = json.loads(_cipher(host, owner).decrypt(row["secret"]))
            return row["generation"], data
        except (InvalidToken, ValueError, TypeError):
            pass
    if row and row["secret"]:
        db.execute(
            """UPDATE makerworld_accounts SET generation='',secret=NULL,expires=0
                     WHERE owner=? AND generation=?""",
            (owner, row["generation"]),
        )
    return "", {}


def _forget(host, owner, generation=None):
    with closing(host.get_conn()) as db, db:
        db.execute(
            """UPDATE makerworld_accounts SET generation='',secret=NULL,expires=0
                      WHERE owner=? AND (? IS NULL OR generation=?)""",
            (owner, generation, generation),
        )


def _connect(host, owner, data):
    verifying = "code" in data
    if verifying:
        code = data.get("code")
        challenge = data.get("challenge")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
            raise MakerWorldError("Indtast koden på seks cifre.", 400, "code")
        if not isinstance(challenge, str) or not re.fullmatch("[0-9a-f]{32}", challenge):
            raise MakerWorldError(CODE_EXPIRED, 409, "restart")
    else:
        account = data.get("email")
        password = data.get("password")
        if (
            not isinstance(account, str)
            or len(account) > 254
            or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", account)
            or not isinstance(password, str)
            or not 1 <= len(password) <= 1024
        ):
            raise MakerWorldError("Indtast e-mail og adgangskode til Bambu Lab.", 400, "login")

    # Persist the rate limit across workers and never put Bambu's token,
    # MFA key, email or password into Flask's client-side session cookie.
    now = int(time.time())
    with closing(host.get_conn()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO makerworld_accounts(owner) VALUES (?)", (owner,))
        db.execute(
            "UPDATE makerworld_accounts SET attempts=0,window_start=? WHERE owner=? AND window_start<=?",
            (now, owner, now - 300),
        )
        if not db.execute(
            "UPDATE makerworld_accounts SET attempts=attempts+1 WHERE owner=? AND attempts<8", (owner,)
        ).rowcount:
            raise MakerWorldError("For mange loginforsøg. Vent fem minutter, og prøv igen.", 429, "limited")
        generation, saved = _read(host, db, owner)
        if verifying:
            if "challenge" not in saved or not secrets.compare_digest(challenge, generation):
                raise MakerWorldError(CODE_EXPIRED, 409, "restart")
        else:
            if "token" in saved:
                raise MakerWorldError("Bambu Cloud er allerede forbundet.", 409, "connected")
            generation = secrets.token_hex(16)
            db.execute(
                "UPDATE makerworld_accounts SET generation=?,secret=NULL,expires=0 WHERE owner=?",
                (generation, owner),
            )

    if verifying:
        result = cloud.confirm(saved["method"], saved["challenge"], code)
    else:
        result = cloud.sign_in(account, password)
    authenticated = "token" in result
    lifetime = result.pop("lifetime", 600)
    secret = _cipher(host, owner).encrypt(json.dumps(result).encode())
    with closing(host.get_conn()) as db, db:
        # Disconnect or a subsequent login supersedes an in-flight reply.
        if not db.execute(
            """UPDATE makerworld_accounts SET generation=?,secret=?,expires=?
                             WHERE owner=? AND generation=?""",
            (
                secrets.token_hex(16) if authenticated else generation,
                secret,
                int(time.time()) + lifetime,
                owner,
                generation,
            ),
        ).rowcount:
            raise MakerWorldError(CODE_EXPIRED, 409, "restart")
    if authenticated:
        return jsonify(ok=True, connected=True)
    return jsonify(ok=True, connected=False, method=result["method"], challenge=generation)


def _folder(host, user, raw):
    if not user or not isinstance(raw, str):
        raise PermissionError
    try:
        folder, dest = host.folder_abs_path(raw)
    except ValueError:
        raise PermissionError from None
    if (
        not folder
        or not dest.is_dir()
        or dest != host.UPLOAD_ROOT.resolve() / folder
        or host._is_print_ready_project_files_folder_path(folder)
        or not host.folder_allows_upload_target(folder, allow_users_subfolders=user.is_admin)
        or not host.permission_allows(host.permission_for_user_folder(user, folder), "upload")
    ):
        raise PermissionError
    return folder, dest


def _model(host, url):
    cloud.ids_from_url(url)
    try:
        return host.makerworld_preview_from_url(url)
    except MakerWorldError:
        raise
    except (TypeError, ValueError, AttributeError, OverflowError):
        raise MakerWorldError(cloud.RETRY) from None


def _preview(host, data):
    model = _model(host, data.get("url"))
    keys = (
        "id",
        "title",
        "creator",
        "cover_url",
        "selected",
        "is_designer",
        "plate_count",
        "print_time_seconds",
        "weight_g",
        "need_ams",
        "compatible_printers",
        "rating",
    )
    choices = [{k: p.get(k) for k in keys} for p in model["profiles"]]
    return jsonify(
        ok=True,
        title=model["title"],
        creator=model["creator"],
        license=model["license"]["label"],
        url=cloud.source_link(model["design_id"]),
        cover_url=model["cover_url"],
        profiles=choices,
    )


def _publish(host, owner, generation, location, model, item, path):
    folder, destination = location
    link = cloud.source_link(model["design_id"], item["id"])
    title = str(model["title"] or "MakerWorld")
    # Use model data, never a path or a temporary URL supplied by the CDN.
    stem = re.sub(r'[/\\:*?"<>|]+', " ", title).encode("utf-8")[:160].decode("utf-8", "ignore").strip(" .")
    name = f"{stem or 'MakerWorld'} - {item['id']}.3mf"
    metadata = {
        k: model[k]
        for k in (
            "source",
            "source_label",
            "title",
            "creator",
            "license",
            "stats",
            "description",
            "design_id",
        )
    }
    metadata.update(
        url=link,
        profiles=[{**item, "selected": True}],
        profiles_count=1,
        files_count=0,
        profiles_section_title="Hentet printprofil",
        cover_url=item.get("cover_url") or model["cover_url"],
    )
    published = None
    try:
        with closing(host.get_conn()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = host.get_user_by_id(owner)
            if _folder(host, user, folder) != location:
                raise PermissionError
            active, connection = _read(host, db, owner)
            if active != generation or not connection.get("token"):
                raise MakerWorldError(cloud.EXPIRED, 409, "expired")
            filename = host._allocate_unique_move_filename(db, folder, name, 0)
            target = destination / filename
            with path.open("rb") as src, target.open("xb") as dst:
                published = target
                shutil.copyfileobj(src, dst, length=1024**2)
            row = host.upsert_file_record(folder, filename, target, user.username, None, transaction=db)
            db.execute(
                """UPDATE files SET model_link_url=?,model_link_source='MakerWorld',model_link_title=?,
                         external_cover_url=?,external_payload_json=? WHERE id=?""",
                (link, title, metadata["cover_url"], json.dumps(metadata, ensure_ascii=False), row["id"]),
            )
            row = db.execute("SELECT * FROM files WHERE id=?", (row["id"],)).fetchone()
            host._insert_activity_log_conn(
                db,
                kind="upload",
                action="completed",
                message="3MF hentet fra MakerWorld",
                folder_path=folder,
                target=filename,
                actor=user.username,
                file_id=row["id"],
            )
    except Exception:
        if published:
            published.unlink(missing_ok=True)
        raise
    try:
        host.enqueue_thumbnail(row["id"])
    except Exception:
        host.app.logger.exception("Could not enqueue MakerWorld thumbnail")
    return host.serialize_file_row(row)


def _import(host, owner, data):
    location = _folder(host, current_user, data.get("folder_path"))
    instance_id = data.get("instance_id")
    if type(instance_id) is not int or not 0 < instance_id < 2**53:
        raise MakerWorldError("Vælg en printprofil.", 400, "profile")
    with closing(host.get_conn()) as db, db:
        generation, saved = _read(host, db, owner)
    if not saved.get("token"):
        raise MakerWorldError(cloud.EXPIRED, 409, "expired")
    if not _slots.acquire(blocking=False):
        raise MakerWorldError("Der hentes allerede filer. Prøv igen om lidt.", 409, "busy")
    try:
        # Re-resolve the exact instance from the public design. Never accept
        # a download URL, bearer, profile key or output filename from the client.
        model = _model(host, data.get("url"))
        selected = next((p for p in model["profiles"] if p["id"] == instance_id), None)
        if not selected:
            raise MakerWorldError(cloud.MISSING, 409, "missing")
        with tempfile.TemporaryDirectory(prefix="fjord3d-makerworld-") as work:
            path = Path(work) / "profile.3mf"
            try:
                cloud.download(model, selected, saved["token"], path)
            except MakerWorldError as exc:
                if exc.reason == "expired":
                    _forget(host, owner, generation)
                raise
            item = _publish(host, owner, generation, location, model, selected, path)
            return jsonify(ok=True, item=item), 201
    finally:
        _slots.release()


def register(host):
    @host.app.route("/api/makerworld/<operation>", methods=["GET", "POST", "DELETE"])
    @login_required
    def makerworld(operation):
        owner = int(current_user.id)
        try:
            if request.method == "GET" and operation == "connection":
                with closing(host.get_conn()) as db, db:
                    _, saved = _read(host, db, owner)
                return jsonify(ok=True, connected=bool(saved.get("token")))
            if not host.printer_api.same_origin("X-Fjord3D-MakerWorld"):
                return jsonify(ok=False, error="Brug Fjord3D via HTTPS for at hente fra MakerWorld."), 403
            if (request.content_length or 0) > 8192:
                return jsonify(ok=False, error="Forespørgslen er for stor."), 413
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify(ok=False, error="Ugyldig forespørgsel."), 400
            if operation == "connection":
                if request.method == "DELETE":
                    _forget(host, owner)
                    return jsonify(ok=True, connected=False)
                if request.method == "POST":
                    return _connect(host, owner, data)
            if request.method == "POST" and operation == "preview":
                return _preview(host, data)
            if request.method == "POST" and operation == "import":
                return _import(host, owner, data)
            return jsonify(ok=False, error="Ukendt handling."), 404
        except PermissionError:
            return jsonify(ok=False, error="Vælg en mappe, hvor du må gemme filer."), 403
        except MakerWorldError as exc:
            return jsonify(ok=False, error=str(exc), reason=exc.reason), exc.status
        except Exception as exc:  # noqa: BLE001 - never include provider secrets in an HTTP 500 or traceback
            # Do not log request data, credentials, provider replies or signed URLs.
            host.app.logger.error("MakerWorld %s failed (%s)", operation, type(exc).__name__)
            return jsonify(ok=False, error="Kunne ikke gennemføre handlingen. Prøv igen."), 500
