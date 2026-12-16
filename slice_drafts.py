"""Private, temporary cut geometry. No part is registered as a library file."""

import hashlib
import json
import re
import secrets
import shutil
import time
from contextlib import closing
from pathlib import Path

from flask import abort, jsonify, request
from flask_login import current_user

LIFETIME = 24 * 3600
EXPIRED = "De midlertidige dele er udløbet. Åbn originalen, og lav snittet igen."
TOKEN = re.compile(r"[0-9a-f]{32}")
PART = re.compile(r"a|b|pins|repaired|(?:part|pack)[0-9]{3}")


def init(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cut_drafts (
            id TEXT PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            version TEXT NOT NULL, parts TEXT NOT NULL, expires INTEGER NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS cut_drafts_expiry ON cut_drafts(expires)")


def fingerprint(row, path):
    st = path.stat()
    key = [row["rel_path"], row["uploaded_at"], st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def _label(key):
    if key.startswith("part"):
        return "Del " + key[-3:]
    if key.startswith("pack"):
        return "Plugs " + key[-3:]
    return {"a": "Del A", "b": "Del B", "pins": "Dyvel", "repaired": "Repareret"}[key]


class Drafts:
    def __init__(self, host, root):
        self.host = host
        self.root = root

    def stage(self, db, actor, row, directory, keys):
        """Called inside the same transaction as the job result and optional PDF."""
        if not keys or len(set(keys)) != len(keys) or not all(PART.fullmatch(key) for key in keys):
            raise ValueError("Ukendt del fra snitværktøjet.")
        token = secrets.token_hex(16)
        version = fingerprint(row, self.host.file_disk_path(row))
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = self.root / token
        folder.mkdir(mode=0o700)
        try:
            sizes = {}
            for key in keys:
                src = directory / (key + ".stl")
                sizes[key] = src.stat().st_size
                shutil.move(str(src), folder / src.name)
            db.execute(
                "INSERT INTO cut_drafts(id,owner,file_id,version,parts,expires) VALUES (?,?,?,?,?,?)",
                (token, actor.id, row["id"], version, json.dumps(sizes), int(time.time()) + LIFETIME),
            )
        except Exception:
            self.discard(token)
            raise
        return token

    def discard(self, token):
        if TOKEN.fullmatch(token):
            shutil.rmtree(self.root / token, ignore_errors=True)

    def _parts(self, db, actor, row, token):
        if not actor.is_admin or not TOKEN.fullmatch(token):
            raise ValueError(EXPIRED)
        record = db.execute(
            "SELECT version,parts FROM cut_drafts WHERE id=? AND owner=? AND file_id=? AND expires>?",
            (token, actor.id, row["id"], int(time.time())),
        ).fetchone()
        if not record or not self.host.user_can_access_file(actor, row, "upload"):
            raise ValueError(EXPIRED)
        source = self.host.file_disk_path(row)
        if not source.is_file() or record["version"] != fingerprint(row, source):
            raise ValueError(EXPIRED)
        return json.loads(record["parts"])

    def resolve(self, db, actor, row, ref):
        """Resolve only a member of this user's own cut of this version of the source."""
        if not isinstance(ref, str) or len(ref) > 64:
            raise ValueError(EXPIRED)
        token, _, key = ref.partition(".")
        if not PART.fullmatch(key):
            raise ValueError(EXPIRED)
        sizes = self._parts(db, actor, row, token)
        path = self.root / token / (key + ".stl")
        if key not in sizes or not path.is_file() or path.stat().st_size != sizes[key]:
            raise ValueError(EXPIRED)
        return path

    def source(self, db, actor, row, data):
        if "draft" in data:
            return self.resolve(db, actor, row, data["draft"])
        return self.host.file_disk_path(row)

    def items(self, db, actor, row, token):
        sizes = self._parts(db, actor, row, token)
        stem = Path(row["filename"]).stem.encode("utf-8")[:180].decode("utf-8", "ignore")
        project = stem + (" - Opdelt" if any(k.startswith("part") for k in sizes) else " - Snit")
        items = []
        for key, size in sizes.items():
            ref = f"{token}.{key}"
            if not (self.root / token / (key + ".stl")).is_file():
                raise ValueError(EXPIRED)
            # The library id remains the permission and slice-job anchor. The
            # opaque reference chooses the actual part on all geometry reads.
            items.append(
                {
                    "id": row["id"],
                    "draft": ref,
                    "project_name": project,
                    "folder_path": row["folder_path"],
                    "filename": f"{stem} - {_label(key)}.stl",
                    "ext": ".stl",
                    "file_size": size,
                    "can_slice": True,
                    "content_url": f"/api/files/{row['id']}/slice-preview/stl?draft={ref}",
                }
            )
        return items

    def prune(self):
        """A queued slice can still need the working files after its tab closes."""
        now = int(time.time())
        with closing(self.host.get_conn()) as db, db:
            if not self.root.is_dir() and not db.execute("SELECT 1 FROM cut_drafts LIMIT 1").fetchone():
                return
            db.execute("BEGIN IMMEDIATE")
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
            active = {r[0] for r in db.execute("SELECT id FROM cut_drafts")}
            # Include directories orphaned by a worker crash or a deleted
            # source account. New directories are created under the same lock.
            unused = [p.name for p in self.root.iterdir() if p.name not in active]
        for token in unused:
            self.discard(token)

    def manage(self):
        if not current_user.is_admin:
            abort(403)
        if (request.content_length or 0) > 32768:
            abort(413)
        body = request.get_json(silent=True)
        ids = body.get("drafts") if isinstance(body, dict) else None
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 512
            or any(not isinstance(token, str) or not TOKEN.fullmatch(token) for token in ids)
            or type(body.get("release")) is not bool
        ):
            return jsonify(ok=False, error="Ugyldige midlertidige dele."), 400
        now = int(time.time())
        release = body["release"]
        with closing(self.host.get_conn()) as db, db:
            db.executemany(
                "UPDATE cut_drafts SET expires=? WHERE id=? AND owner=? AND expires>?",
                [(0 if release else now + LIFETIME, token, current_user.id, now) for token in set(ids)],
            )
        if release:
            self.prune()
        return jsonify(ok=True)
