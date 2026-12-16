"""Private, temporary cut geometry. No part is registered as a library file."""

import hashlib
import json
import os
import re
import secrets
import shutil
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from flask import abort, jsonify, request
from flask_login import current_user

import slice_draft_3mf
import slice_geometry
import slice_stl

LIFETIME = 15 * 60
EXPIRED = "De midlertidige dele er udløbet. Åbn originalen, og lav snittet igen."
TOKEN = re.compile(r"[0-9a-f]{32}")
PART = re.compile(r"a|b|pins|repaired|(?:part|pack)[0-9]{3}")


def init(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cut_drafts (
            id TEXT PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            version TEXT NOT NULL, parts TEXT NOT NULL, expires INTEGER NOT NULL, bundle TEXT
        )
    """)
    if "bundle" not in {r[1] for r in conn.execute("PRAGMA table_info(cut_drafts)")}:
        conn.execute("ALTER TABLE cut_drafts ADD COLUMN bundle TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS cut_drafts_expiry ON cut_drafts(expires)")
    conn.execute("CREATE INDEX IF NOT EXISTS cut_drafts_bundle ON cut_drafts(bundle)")
    # A tab can close before its first HTTP response or while the worker is
    # finishing a cut. A late result must never recreate a closed workspace.
    conn.execute("CREATE TABLE IF NOT EXISTS cut_closed (bundle TEXT PRIMARY KEY, expires INTEGER NOT NULL)")


@dataclass(frozen=True)
class Member:
    archive: Path
    ref: str
    size: int

    def is_file(self):
        return self.archive.is_file()

    def descriptor(self):
        return {"archive": str(self.archive), "ref": self.ref, "size": self.size}


def valid_model(source):
    return source.is_file() and (
        isinstance(source, Member)
        or (source.suffix.lower() in {".stl", ".3mf"} and not source.name.lower().endswith(".gcode.3mf"))
    )


def workspace_id(owner, workspace):
    if not isinstance(workspace, str) or not TOKEN.fullmatch(workspace):
        raise ValueError("Ugyldigt midlertidigt projekt.")
    return hashlib.sha256(f"{owner}:{workspace}".encode()).hexdigest()[:32]


def _revision(path):
    try:
        st = path.stat()
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns
    except FileNotFoundError:
        return None


def fingerprint(row, path):
    # Adding another cut replaces the ZIP without changing its existing volumes.
    if isinstance(path, Member):
        return hashlib.sha256(json.dumps(path.descriptor()).encode()).hexdigest()
    revision = _revision(path)
    if revision is None:
        raise ValueError(EXPIRED)
    key = [row["rel_path"], row["uploaded_at"], *revision]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


class Publication:
    """Build outside the SQLite write lock, then swap the complete archive atomically."""

    def __init__(self, path):
        self.path = path
        self.previous = _revision(path)
        self.token = secrets.token_hex(16)
        self.sizes = {}
        self.backup = None
        self.published = False

    def options(self):
        return {"token": self.token, "previous": str(self.path) if self.previous else None}

    def publish(self, db, directory):
        if (
            self.previous != _revision(self.path)
            or db.execute("SELECT 1 FROM cut_closed WHERE bundle=?", (self.path.stem,)).fetchone()
        ):
            raise ValueError(EXPIRED)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.previous:
            self.backup = directory / "previous.3mf"
            os.link(self.path, self.backup)
        (directory / slice_draft_3mf.ARCHIVE).replace(self.path)
        self.published = True

    def rollback(self):
        if self.published:
            if self.backup:
                self.backup.replace(self.path)
            else:
                self.path.unlink(missing_ok=True)


class Drafts:
    def __init__(self, host, root):
        self.host = host
        self.root = root

    def prepare(self, actor, source, options):
        action = options.get("action", "cut")
        if action not in ("cut", "divide") and not (action == "repair" and "draft" in options):
            return None
        if "workspace" in options:
            bundle = workspace_id(actor.id, options["workspace"])
            if isinstance(source, Member) and source.archive.stem != bundle:
                raise ValueError(EXPIRED)
        elif isinstance(source, Member):
            bundle = source.archive.stem
        else:
            bundle = secrets.token_hex(16)
        return Publication(self.root / (bundle + ".3mf"))

    def stage(self, db, actor, row, directory, keys, publication):
        """Called inside the same transaction as the job result and optional PDF."""
        if (
            not publication
            or not keys
            or list(publication.sizes) != keys
            or not all(PART.fullmatch(key) for key in keys)
        ):
            raise ValueError("Ukendt del fra snitværktøjet.")
        version = fingerprint(row, self.host.file_disk_path(row))
        publication.publish(db, directory)
        db.execute(
            "INSERT INTO cut_drafts(id,owner,file_id,version,parts,expires,bundle) VALUES (?,?,?,?,?,?,?)",
            (
                publication.token,
                actor.id,
                row["id"],
                version,
                json.dumps(publication.sizes),
                int(time.time()) + LIFETIME,
                publication.path.stem,
            ),
        )
        return publication.token

    def _parts(self, db, actor, row, token):
        if not actor.is_admin or not TOKEN.fullmatch(token):
            raise ValueError(EXPIRED)
        record = db.execute(
            "SELECT version,parts,bundle FROM cut_drafts WHERE id=? AND owner=? AND file_id=? AND expires>?",
            (token, actor.id, row["id"], int(time.time())),
        ).fetchone()
        if not record or not self.host.user_can_access_file(actor, row, "upload"):
            raise ValueError(EXPIRED)
        source = self.host.file_disk_path(row)
        if not source.is_file() or record["version"] != fingerprint(row, source):
            raise ValueError(EXPIRED)
        archive = self.root / (record["bundle"] + ".3mf") if record["bundle"] else None
        if archive and not archive.is_file():
            raise ValueError(EXPIRED)
        return json.loads(record["parts"]), archive

    def resolve(self, db, actor, row, ref):
        """Resolve only a member of this user's own cut of this version of the source."""
        if not isinstance(ref, str) or len(ref) > 64:
            raise ValueError(EXPIRED)
        token, _, key = ref.partition(".")
        if not PART.fullmatch(key):
            raise ValueError(EXPIRED)
        sizes, archive = self._parts(db, actor, row, token)
        if key not in sizes:
            raise ValueError(EXPIRED)
        if archive:
            return Member(archive, ref, sizes[key])
        # A previous installation can still have an open, short-lived draft.
        path = self.root / token / (key + ".stl")
        if not path.is_file() or path.stat().st_size != sizes[key]:
            raise ValueError(EXPIRED)
        return path

    def source(self, db, actor, row, data):
        if "draft" in data:
            return self.resolve(db, actor, row, data["draft"])
        return self.host.file_disk_path(row)

    def items(self, db, actor, row, token):
        sizes, archive = self._parts(db, actor, row, token)
        stem = Path(row["filename"]).stem.encode("utf-8")[:180].decode("utf-8", "ignore")
        project = stem + (" - Opdelt" if any(k.startswith("part") for k in sizes) else " - Snit")
        items = []
        for key, size in sizes.items():
            ref = f"{token}.{key}"
            if not archive and not (self.root / token / (key + ".stl")).is_file():
                raise ValueError(EXPIRED)
            # The library id remains the permission and slice-job anchor. The
            # opaque reference chooses the actual part on all geometry reads.
            items.append(
                {
                    "id": row["id"],
                    "draft": ref,
                    "project_name": project,
                    "folder_path": row["folder_path"],
                    "filename": f"{stem} - {slice_draft_3mf.label(key)}.stl",
                    "ext": ".stl",
                    "file_size": size,
                    "can_slice": True,
                    "content_url": f"/api/files/{row['id']}/slice-preview/stl?draft={ref}",
                }
            )
        return items

    def materialize(self, payload, directory):
        """Only Studio needs standalone paths. Use its private, per-job scratch space."""
        cached = {}

        def path(source):
            if not isinstance(source, dict):
                return source
            archive = Path(source["archive"])
            ref = source["ref"]
            token, _, key = ref.partition(".")
            if (
                archive.parent != self.root
                or not TOKEN.fullmatch(archive.stem)
                or archive.suffix != ".3mf"
                or not TOKEN.fullmatch(token)
                or not PART.fullmatch(key)
            ):
                raise ValueError(EXPIRED)
            if ref not in cached:
                target = directory / f"part-{len(cached)}.stl"
                slice_stl.write_binary(slice_geometry.draft_mesh(source), target)
                cached[ref] = str(target)
            return cached[ref]

        if payload.get("cut_input"):
            payload["cut_input"] = path(payload["cut_input"])
        for item in (payload.get("geometry") or {}).get("parts", []):
            item["path"] = path(item["path"])
        plate = payload.get("plate") or {}
        if "extra" in plate:
            plate["extra"] = [path(item) for item in plate["extra"]]
        for item in (plate.get("layout") or {}).get("objects", [])[1:]:
            if "path" in item:
                item["path"] = path(item["path"])

    def prune(self):
        """A queued slice can still need the working files after its tab closes."""
        now = int(time.time())
        with closing(self.host.get_conn()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM cut_closed WHERE expires<=?", (now,))
            if not self.root.is_dir():
                # The database may have survived a container restart without
                # the private scratch directory.
                db.execute("DELETE FROM cut_drafts")
                return
            expired = db.execute(
                """SELECT id FROM cut_drafts d WHERE expires<=?
                   AND NOT EXISTS (SELECT 1 FROM slice_jobs WHERE instr(payload,d.id)>0)
                   AND NOT EXISTS (SELECT 1 FROM cut_jobs WHERE state IN ('queued','running')
                                   AND instr(options,d.id)>0)""",
                (now,),
            ).fetchall()
            db.executemany("DELETE FROM cut_drafts WHERE id=?", [(r[0],) for r in expired])
            active = {r[0] for r in db.execute("SELECT COALESCE(bundle || '.3mf',id) FROM cut_drafts")}
            # Unlink under the publication lock so another worker cannot reuse
            # the same workspace path between listing and removal.
            legacy = []
            for path in self.root.iterdir():
                if path.name in active:
                    continue
                if path.suffix == ".3mf" and TOKEN.fullmatch(path.stem):
                    path.unlink(missing_ok=True)
                elif TOKEN.fullmatch(path.name):
                    legacy.append(path)
        for folder in legacy:
            shutil.rmtree(folder, ignore_errors=True)

    def manage(self):
        if not current_user.is_admin:
            abort(403)
        if (request.content_length or 0) > 32768:
            abort(413)
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(ok=False, error="Ugyldige midlertidige dele."), 400
        ids = body.get("drafts", [])
        workspace = body.get("workspace")
        try:
            bundle = workspace_id(current_user.id, workspace) if workspace is not None else None
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        if (
            not isinstance(ids, list)
            or not (ids or bundle)
            or len(ids) > 512
            or any(not isinstance(token, str) or not TOKEN.fullmatch(token) for token in ids)
            or type(body.get("release")) is not bool
        ):
            return jsonify(ok=False, error="Ugyldige midlertidige dele."), 400
        now = int(time.time())
        release = body["release"]
        expires = 0 if release else now + LIFETIME
        with closing(self.host.get_conn()) as db, db:
            if bundle:
                if release:
                    db.execute("INSERT OR REPLACE INTO cut_closed VALUES (?,?)", (bundle, now + 3 * 3600))
                    db.execute(
                        """UPDATE cut_jobs SET state='canceled',updated=? WHERE owner=?
                           AND state IN ('queued','running') AND (
                               json_extract(options,'$.workspace')=? OR
                               substr(json_extract(options,'$.draft'),1,32) IN
                               (SELECT id FROM cut_drafts WHERE bundle=? AND owner=?))""",
                        (now, current_user.id, workspace, bundle, current_user.id),
                    )
                db.execute(
                    "UPDATE cut_drafts SET expires=? WHERE bundle=? AND owner=? AND expires>?",
                    (expires, bundle, current_user.id, now),
                )
            else:
                db.executemany(
                    "UPDATE cut_drafts SET expires=? WHERE id=? AND owner=? AND expires>?",
                    [(expires, token, current_user.id, now) for token in set(ids)],
                )
        if release:
            self.prune()
        return jsonify(ok=True)
