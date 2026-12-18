"""One bounded geometry worker per installation, independent of the browser."""

import hashlib
import json
import logging
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from flask import abort, jsonify, request
from flask_login import current_user, login_required

import slice_drafts
from slice_drafts import fingerprint

LOG = logging.getLogger(__name__)
MIB = 1024**2
MEMORY = "Hukommelsesgrænsen blev nået. Prøv mindre dele under Opdel model."
DISK = "Der er ikke nok midlertidig diskplads til modellen. Frigør plads eller vælg en mindre fil."
TIMEOUT = "Beregningen tog for lang tid. Prøv en enklere opdeling."
CRASH = "Geometrimotoren stoppede uventet. Kontrollér overfladen og prøv andre mål."
CHANGED = "Originalen er flyttet eller ændret. Åbn modellen igen."
INTERRUPTED = "Beregningen blev afbrudt. Start den igen."
ACTIVE = ("queued", "running")
# A completed preview can be reused for an hour. Its cut tree and signature
# must come from the same planner as the subsequent export.
PREVIEW_VERSION = 5


class JobError(Exception):
    """Only these errors may be returned to a client."""


def init(conn):
    slice_drafts.init(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cut_jobs (
          id TEXT PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
          version TEXT NOT NULL, action TEXT NOT NULL, options TEXT NOT NULL,
          state TEXT NOT NULL, updated INTEGER NOT NULL,
          progress TEXT, error TEXT, result TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS cut_jobs_owner ON cut_jobs(owner,file_id,state)")


def setting(key, default, low, high):
    try:
        return min(high, max(low, int(os.getenv("CUT_" + key, str(default)))))
    except ValueError:
        return default


def _memory(pid):
    try:
        with open(f"/proc/{pid}/status", encoding="ascii") as status:
            data = {
                line.split(":")[0]: int(line.split()[1])
                for line in status
                if line.startswith(("VmHWM:", "VmSize:"))
            }
        return data.get("VmHWM", 0) // 1024, data.get("VmSize", 0) // 1024
    except (OSError, ValueError):
        return 0, 0


def _disk(directory):
    total = 0
    for root, _, names in os.walk(directory):
        for name in names:
            try:
                total += (Path(root) / name).stat().st_size
            except FileNotFoundError:
                pass
    return total


def run(source, options, directory, tick=None, *, publication=None):
    """Run isolated geometry code without tying stdout draining to HTTP."""
    ram = setting("MEMORY_MB", 1536, 256, 8192)
    disk = setting("DISK_MB", 3072, 128, 16384)
    deadline = time.monotonic() + setting("TIMEOUT_SEC", 1200, 30, 7200)
    cpus = setting("CPUS", 2, 1, 8)
    address = max(3072, ram * 2 + 1024)
    env = dict(
        os.environ,
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MALLOC_ARENA_MAX="2",
        FJORD_CUT_CPUS=str(cpus),
        FJORD_CUT_PARENT=str(os.getpid()),
        FJORD_CUT_DISK_MB=str(disk),
        FJORD_CUT_AS_MB=str(address),
        TMPDIR=str(directory),
    )
    worker = Path(__file__).with_name("slice_cut.py")
    private = {}
    if isinstance(source, slice_drafts.Member):
        private["input"] = source.descriptor()
        source = source.archive
    if publication:
        private["draft"] = publication.options()
    if shutil.disk_usage(directory).free < 128 * MIB:
        raise JobError(DISK)
    peak = 0
    progress = {"percent": 0, "stage": "Starter beregning"}
    with (
        (directory / "result.json").open("w+b") as output,
        (directory / "error.log").open("w+b") as errors,
    ):
        with subprocess.Popen(
            [sys.executable, str(worker), str(source), str(directory), json.dumps(private)],
            cwd=directory,
            env=env,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=errors,
        ) as proc:
            try:
                proc.stdin.write(json.dumps(options).encode())
                proc.stdin.close()
                while proc.poll() is None:
                    rss, virtual = _memory(proc.pid)
                    peak = max(peak, rss)
                    if peak > ram or virtual > address - 128:
                        raise JobError(MEMORY)
                    if time.monotonic() > deadline:
                        raise JobError(TIMEOUT)
                    if _disk(directory) > disk * MIB or shutil.disk_usage(directory).free < 64 * MIB:
                        raise JobError(DISK)
                    if tick:
                        try:
                            progress = json.loads((directory / "progress.json").read_text())
                        except FileNotFoundError:
                            pass
                        tick(dict(progress, peak_mb=peak))
                    try:
                        proc.wait(timeout=0.25)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        if _disk(directory) > disk * MIB:
            raise JobError(DISK)
        if proc.returncode:
            LOG.error(
                "Cut worker exit=%s action=%s peak=%s MiB",
                proc.returncode,
                options.get("action"),
                peak,
            )
            if proc.returncode == -getattr(signal, "SIGXFSZ", 25):
                raise JobError(DISK)
            if proc.returncode == -9 or peak > ram * 0.9:
                raise JobError(MEMORY)
            raise JobError(CRASH)
        output.seek(0)
        try:
            result = json.loads(output.read(4 * MIB))
        except ValueError as exc:
            raise JobError(CRASH) from exc
        if result.get("error"):
            raise JobError(result["error"])
        if publication:
            publication.sizes = result.pop("draft_sizes")
        result["peak_mb"] = max(peak, result.get("peak_mb", 0))
        if result["peak_mb"] > ram:
            raise JobError(MEMORY)
        return result


class CutQueue:
    def __init__(self, host):
        self.host = host
        self.drafts = slice_drafts.Drafts(host, self.scratch / "drafts")
        self.lock = threading.Lock()
        self.start_lock = threading.Lock()
        self.event = threading.Event()
        self.thread = None

    @contextmanager
    def exclusive(self, block=True):
        if not self.lock.acquire(blocking=block):
            raise BlockingIOError
        try:
            with self.host.DB_PATH.with_suffix(".cut.lock").open("a") as lock:
                if os.name == "posix":
                    import fcntl

                    fcntl.flock(lock, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
                yield
        finally:
            self.lock.release()

    def start(self):
        with self.start_lock:
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, name="geometry-queue", daemon=True)
                self.thread.start()
            self.event.set()

    def _loop(self):
        while True:
            requested = self.event.wait(60)
            if requested:
                self.event.clear()
            try:
                if requested:
                    with self.exclusive():
                        self.drain()
                self.drafts.prune()
            except Exception:
                LOG.exception("Could not drain cut queue")
                time.sleep(3)
                self.event.set()

    @property
    def scratch(self):
        name = hashlib.sha256(str(self.host.DB_PATH).encode()).hexdigest()[:16]
        return Path(tempfile.gettempdir()) / f"fjord-cut-{name}"

    def directory(self):
        # A completed 3MF can then be moved atomically on the same filesystem.
        base = self.drafts.root.parent
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=base, prefix="job-")

    def drain(self):
        # Only the holder of the OS lock can own a running row. Never replay
        # an interrupted publisher. Its commit includes the terminal state.
        with closing(self.host.get_conn()) as db, db:
            db.execute(
                "UPDATE cut_jobs SET state='error',error=? WHERE state='running'",
                (INTERRUPTED,),
            )
            db.execute(
                "DELETE FROM cut_jobs WHERE state!='queued' AND updated<?",
                (time.time() - 86400,),
            )
        self.scratch.mkdir(mode=0o700, exist_ok=True)
        for folder in self.scratch.glob("job-*"):
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
        while True:
            with closing(self.host.get_conn()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                job = db.execute(
                    "SELECT * FROM cut_jobs WHERE state='queued' ORDER BY rowid LIMIT 1"
                ).fetchone()
                if not job:
                    return
                db.execute("UPDATE cut_jobs SET state='running' WHERE id=?", (job["id"],))
            try:
                self.process(job)
            except JobError as exc:
                self.fail(job, str(exc))
            except Exception:
                LOG.exception("Cut job %s failed", job["id"])
                self.fail(
                    job,
                    "Beregningen kunne ikke gennemføres. Kontrollér modellen og ledig diskplads.",
                )

    def fail(self, job, error):
        with closing(self.host.get_conn()) as db, db:
            db.execute(
                "UPDATE cut_jobs SET state='error',error=?,updated=? WHERE id=? AND state='running'",
                (error, time.time(), job["id"]),
            )

    def source(self, job):
        host = self.host
        user = host.get_user_by_id(job["owner"])
        with closing(host.get_conn()) as db:
            row = db.execute("SELECT * FROM files WHERE id=?", (job["file_id"],)).fetchone()
            if not row or not user or not user.is_admin or not host.user_can_access_file(user, row, "upload"):
                raise JobError("Adgangen til modellen er ændret.")
            try:
                path = self.drafts.source(db, user, row, json.loads(job["options"]))
            except ValueError as exc:
                raise JobError(str(exc)) from exc
        if not path.is_file() or job["version"] != fingerprint(row, path):
            raise JobError(CHANGED)
        return user, row, path

    def process(self, job):
        host = self.host
        user, _, source = self.source(job)
        last = None

        def tick(progress):
            nonlocal last
            with closing(host.get_conn()) as db, db:
                if progress != last:
                    changed = db.execute(
                        "UPDATE cut_jobs SET progress=?,updated=? WHERE id=? AND state='running'",
                        (json.dumps(progress), time.time(), job["id"]),
                    ).rowcount
                    last = progress
                else:
                    changed = db.execute(
                        "SELECT 1 FROM cut_jobs WHERE id=? AND state='running'",
                        (job["id"],),
                    ).fetchone()
                if not changed:
                    raise JobError("Annulleret.")

        with self.directory() as tmp:
            directory = Path(tmp)
            options = json.loads(job["options"])
            publication = self.drafts.prepare(user, source, options)
            result = run(source, options, directory, tick, publication=publication)
            tick({"percent": 99, "stage": "Klargør resultat", "peak_mb": result["peak_mb"]})
            user, row, _ = self.source(job)

            def done(db, records=(), guide=None, draft=None):
                if not source.is_file() or job["version"] != fingerprint(row, source):
                    raise JobError(CHANGED)
                if draft:
                    result["draft_id"] = draft
                elif records:
                    result["files"] = [r["id"] for r in records]
                if draft or records:
                    result["guide_id"] = guide["id"] if guide else None
                if not db.execute(
                    "UPDATE cut_jobs SET state='ready',result=?,updated=? WHERE id=? AND state='running'",
                    (json.dumps(result), time.time(), job["id"]),
                ).rowcount:
                    raise JobError("Annulleret.")

            if "parts" in result:
                host._store_cut_parts(
                    row,
                    directory,
                    result["parts"],
                    guide=result.pop("guide", False),
                    actor=user,
                    complete=done,
                    publication=publication,
                    temporary=job["action"] != "repair" or "draft" in options,
                )
            else:
                with closing(host.get_conn()) as db, db:
                    done(db)

    def submit(self, row, source, body):
        action = body.get("action")
        if action not in ("preview", "divide", "inspect", "repair"):
            return jsonify(ok=False, error="Ugyldig handling."), 400
        job_id = secrets.token_hex(16)
        owner = current_user.id
        version = fingerprint(row, source)
        if action == "preview":
            body = {**body, "_planner": PREVIEW_VERSION}
        payload = json.dumps(body, sort_keys=True)
        with closing(self.host.get_conn()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT id,state FROM cut_jobs WHERE owner=? AND file_id=? AND version=?
                                   AND options=? AND (state IN ('queued','running') OR
                                   (action IN ('preview','inspect') AND state='ready' AND updated>?))
                                   ORDER BY rowid DESC LIMIT 1""",
                (owner, row["id"], version, payload, time.time() - 3600),
            ).fetchone()
            if existing:
                if existing["state"] == "queued":
                    self.start()
                return jsonify(ok=True, job_id=existing["id"]), 202
            if (
                db.execute("SELECT count(*) FROM cut_jobs WHERE state IN ('queued','running')").fetchone()[0]
                >= 24
            ):
                return jsonify(ok=False, error="Køen er fuld. Prøv igen senere."), 429
            db.execute(
                """INSERT INTO cut_jobs(id,owner,file_id,version,action,options,state,updated)
                          VALUES(?,?,?,?,?,?,'queued',?)""",
                (job_id, owner, row["id"], version, action, payload, time.time()),
            )
        self.start()
        return jsonify(ok=True, job_id=job_id), 202

    def endpoint(self, file_id, job_id):
        if not current_user.is_admin:
            abort(403)
        with closing(self.host.get_conn()) as db, db:
            job = db.execute(
                "SELECT rowid,* FROM cut_jobs WHERE file_id=? AND id=? AND owner=?",
                (file_id, job_id, current_user.id),
            ).fetchone()
            if not job:
                return jsonify(ok=False, error="Opgaven er udløbet eller blev ikke fundet."), 404
            if request.method == "POST":
                changed = db.execute(
                    """UPDATE cut_jobs SET state='canceled',updated=?
                                      WHERE id=? AND state IN ('queued','running')""",
                    (time.time(), job_id),
                )
                if changed.rowcount:
                    return jsonify(ok=True, state="canceled")
                # A publication may have completed while cancel was in flight.
                job = db.execute("SELECT rowid,* FROM cut_jobs WHERE id=?", (job_id,)).fetchone()
            try:
                user, row, _ = self.source(job)
            except JobError as exc:
                return jsonify(ok=False, error=str(exc)), 409
            data = {"ok": True, "state": job["state"], "action": job["action"], "job_id": job_id}
            if job["state"] == "queued":
                data["position"] = db.execute(
                    "SELECT COUNT(*) FROM cut_jobs WHERE rowid<=? AND state IN ('queued','running')",
                    (job["rowid"],),
                ).fetchone()[0]
            if job["state"] == "running":
                data.update(json.loads(job["progress"] or "{}"))
            if job["state"] == "error":
                data["error"] = job["error"]
            if job["state"] == "ready":
                result = json.loads(job["result"])

                def item(key):
                    r = db.execute("SELECT * FROM files WHERE id=?", (key,)).fetchone()
                    if not r or not self.host.user_can_access_file(user, r, "view"):
                        raise JobError("En resultatfil er flyttet eller slettet.")
                    return self.host.serialize_file_row(r)

                if "draft_id" in result or "files" in result:
                    try:
                        if "draft_id" in result:
                            result["items"] = self.drafts.items(db, user, row, result.pop("draft_id"))
                        else:
                            result["items"] = [item(k) for k in result.pop("files")]
                        guide = result.pop("guide_id")
                        result["guide"] = item(guide) if guide else None
                    except (JobError, ValueError) as exc:
                        return jsonify(ok=False, error=str(exc)), 409
                data.update(result, percent=100)
            return jsonify(data)


def register(host):
    queue = CutQueue(host)
    host.app.add_url_rule(
        "/api/slice/drafts", "manage_cut_drafts", login_required(queue.drafts.manage), methods=["POST"]
    )
    host.app.add_url_rule(
        "/api/files/<int:file_id>/cut-jobs/<job_id>",
        "cut_status",
        login_required(queue.endpoint),
        methods=["GET"],
    )
    host.app.add_url_rule(
        "/api/files/<int:file_id>/cut-jobs/<job_id>/cancel",
        "cut_cancel",
        login_required(queue.endpoint),
        methods=["POST"],
    )
    return queue
