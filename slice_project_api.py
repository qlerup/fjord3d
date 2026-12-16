"""Save a trusted, freshly generated 3MF into the ordinary Fjord3D library."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

from flask import jsonify, request
from flask_login import current_user, login_required

import filament_profiles
import printer_filaments
import slice_project as project
import slice_drafts

_lock = threading.BoundedSemaphore(1)
MAX_REQUEST = 24 * 1024**2


def _native_settings(app, directory, plates, private):
    """Ask the installed Studio for full presets, without opening any uploaded ZIP.

    Marking a partial preset as a Studio project can crash its importer. Only
    accept complete CLI output for the selected, account-authorized profiles.
    """
    base = plates[0]
    rows = project.palette(plates)
    exe = app._resolve_bambustudio_executable()
    root = app._find_bambu_profile_root(exe)
    machine, process, _ = app._resolve_selected_profile_jsons(
        exe, base["printer"], base["process"], "", auto_pick_when_blank=False)
    if not root or not machine or not process:
        raise ValueError("Printerens Studio-profiler mangler.")
    own = filament_profiles.materialize(directory, private, root)
    profiles = []
    for row in rows:
        path = own.get(row["profile"])
        if not path:
            raw = app._pick_profile_json(root / "filament", row["profile"], fallback_first=False)
            path = raw and app._materialize_bambu_cli_profile_json(exe, raw, "filament")
        if not path:
            raise ValueError("En filamentprofil mangler i Studio.")
        profiles.append(path)
    output = directory / "project_settings.config"
    cmd = [exe, "--load-settings", machine + ";" + process, "--load-filaments", ";".join(profiles),
           "--filament-colour=" + ";".join(row["color"] for row in rows), "--export-settings", str(output)]
    proc, _ = app._run_bambu_with_runtime_fallback(cmd, exe)
    if proc.returncode or not output.is_file() or output.stat().st_size > project.MAX_META:
        raise ValueError("Studio kunne ikke eksportere kombinationen af printer og filamenter.")
    cfg = json.loads(output.read_text(encoding="utf-8"))
    if (not isinstance(cfg, dict) or cfg.get("printer_settings_id") != base["printer"]
            or cfg.get("print_settings_id") != base["process"]
            or cfg.get("filament_settings_id") != [r["profile"] for r in rows]
            or not all(cfg.get(k) for k in ("nozzle_diameter", "printable_area", "filament_type", "layer_height"))):
        raise ValueError("Studio kunne ikke bevare de valgte profiler. Kontrollér pladens filamenter.")
    return cfg


def _destination(app, folder):
    if not isinstance(folder, str) or not folder.strip():
        raise ValueError("Vælg en mappe til projektet.")
    folder, location = app.folder_abs_path(folder)
    if (app._is_print_ready_project_files_folder_path(folder)
            or not app.folder_allows_upload_target(folder, allow_users_subfolders=current_user.is_admin)
            or not app.permission_allows(app.permission_for_user_folder(current_user, folder), "upload")):
        raise PermissionError
    if not location.is_dir():
        raise ValueError("Mappen findes ikke længere.")
    return folder, location


def _source(app, db, fid, draft):
    row = db.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    if not row or not app.user_can_access_file(current_user, row, "upload"):
        raise PermissionError
    path = (app.cut_queue.drafts.resolve(db, current_user, row, draft)
            if draft is not None else app.file_disk_path(row))
    if isinstance(path, slice_drafts.Member):
        return path.descriptor(), row["uploaded_at"], path.size, draft
    if not slice_drafts.valid_model(path):
        raise ValueError("Alle modeller skal være tilgængelige STL- eller 3MF-filer.")
    stat = path.stat()
    return str(path), row["uploaded_at"], stat.st_size, stat.st_mtime_ns


def _publish(app, target, name, snapshots, archive, plates):
    created = None
    try:
        with closing(app.get_conn()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            folder, destination = _destination(app, target)
            if any(_source(app, db, *key) != old for key, old in snapshots.items()):
                raise ValueError("En kildefil er ændret under lagring. Åbn modellen igen.")
            filename = app._allocate_unique_move_filename(db, folder, name, 0)
            path = destination / filename
            with archive.open("rb") as src, path.open("xb") as dst:
                created = path
                shutil.copyfileobj(src, dst)
            row = app.upsert_file_record(folder, filename, path, current_user.username, None, transaction=db)
            printer_filaments.save_project_spools(db, row, int(current_user.id), plates)
    except Exception:
        if created:
            created.unlink(missing_ok=True)
        raise
    try:
        app.enqueue_thumbnail(row["id"])
    except Exception:
        app.app.logger.exception("Could not enqueue 3MF thumbnail")
    return app.serialize_file_row(row)


def _save(app, body):
    target, _ = _destination(app, body.get("folder"))
    name = body.get("name")
    if not isinstance(name, str) or any(c in name for c in "/\\\x00"):
        raise ValueError("Skriv et projektnavn uden mappe.")
    name = name.strip()
    if name.lower().endswith(".3mf"):
        name = name[:-4].strip()
    if not name.strip(". ") or name.lower().rstrip(". ").endswith(".gcode") or len(name.encode()) > 210:
        raise ValueError("Vælg et kort projektnavn uden .gcode.")
    name = app.sanitize_filename(name + ".3mf")
    uid = int(current_user.id)
    data = app._read_bambustudio_profiles()
    info, snapshots, selected = {}, {}, {}
    with closing(app.get_conn()) as db:
        own = filament_profiles.list_profiles(db, uid)
        machines = filament_profiles.extend(app._slice_machine_catalog(data, info), own)
        info.update({p["name"]: p for p in own})
        plates = project.prepare(body.get("plates"), machines, data.get("printer_beds", {}), info)
        for plate in plates:
            selected.update(filament_profiles.snapshot(db, uid, plate["rows"][0]["profile"], plate))
            for part in plate["models"]:
                key = part.pop("file_id"), part.pop("draft", None)
                if key not in snapshots:
                    snapshots[key] = _source(app, db, *key)
                part["path"] = snapshots[key][0]
    with tempfile.TemporaryDirectory(prefix="fjord-project-") as tmp:
        directory = Path(tmp)
        settings = _native_settings(app, directory, plates, selected)
        path = directory / "project.3mf"
        worker = subprocess.run(
            [sys.executable, str(app.ROOT_DIR / "slice_project.py"), str(path)],
            input=json.dumps(dict(plates=plates, studio=settings), allow_nan=False).encode(),
            capture_output=True, timeout=115,
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})
        if worker.returncode:
            raise ValueError("Modellerne er for store eller kunne ikke læses.")
        result = json.loads(worker.stdout)
        if not result.get("ok"):
            raise ValueError(result.get("error", "Kunne ikke oprette projektet."))
        return _publish(app, target, name, snapshots, path, body["plates"])


def register(app):
    @app.app.post("/api/slice/projects")
    @login_required
    def save_slice_project():
        if not current_user.is_admin:
            return jsonify(ok=False, error="Ingen adgang."), 403
        if not request.is_json or not request.content_length or request.content_length > MAX_REQUEST:
            return jsonify(ok=False, error="Projektbeskrivelsen skal være JSON på højst 24 MB."), 413
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(ok=False, error="Ugyldigt projekt."), 400
        if not _lock.acquire(blocking=False):
            return jsonify(ok=False, error="Et andet projekt gemmes. Prøv igen om lidt."), 409
        try:
            return jsonify(ok=True, item=_save(app, body)), 201
        except subprocess.TimeoutExpired:
            return jsonify(ok=False, error="Projektet tog for lang tid at gemme."), 408
        except PermissionError:
            return jsonify(ok=False, error="Ingen adgang til mappen eller en af modellerne."), 403
        except (ValueError, OverflowError) as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except Exception:
            app.app.logger.exception("Could not save 3MF")
            return jsonify(ok=False, error="Kunne ikke gemme 3MF-projektet."), 500
        finally:
            _lock.release()
