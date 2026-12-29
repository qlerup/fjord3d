"""Fjord3D printer controls. No cloud login, UI automation or generic MQTT API."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import json
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
from flask import Response, abort, jsonify, request, send_file
from flask_login import login_required, current_user

import bambu_camera as camera
import bambu_lan as lan
import bambu_report
from bambu_report import DUAL, MODELS, stock_names, studio_models, verify_model
import printer_filaments as filaments
import printer_store as store

# Studio's device illustrations are larger than the 180 px preset covers.
# The filenames in the bundled images directory have inconsistent casing.
_PRINTER_IMAGES = {
    "H2D": "printer_thumbnail_h2d_png.png",
    "H2D Pro": "printer_thumbnail_o1e_png.png",
    "H2C": "printer_thumbnail_o1c_png.png",
    "H2S": "printer_thumbnail_o1s_png.png",
    "H3C": "printer_thumbnail_N10_png.png",
    "P3C": "printer_thumbnail_N11_png.png",
    "P2S": "printer_thumbnail_N7_png.png",
    "P1P": "printer_thumbnail_p1p_png.png",
    "P1S": "printer_thumbnail_p1s_png.png",
    "X2D": "printer_thumbnail_N6_png.png",
    "X1": "printer_thumbnail_png.png",
    "X1 Carbon": "printer_thumbnail_x1c_png.png",
    "X1E": "printer_thumbnail_x1e_png.png",
    "A2L": "printer_preview_N9.png",
    "A1": "printer_thumbnail_n2s_png.png",
    "A1 mini": "printer_thumbnail_n1_png.png",
}

# Keep web threads available for controls even when two streams are open.
_streams = threading.BoundedSemaphore(3)
_discovery = threading.Lock()
_ACTIONS = {"discover", "probe", "test", "pair", "discard", "forget", "retest", "status", "notify", "filaments",
            "control", "camera", "calibrations", "save", "delete-history", "plan", "print", "progress"}


def digest(stream):
    stream.seek(0)
    return hashlib.file_digest(stream, "sha256").hexdigest()


def same_origin(header="X-Fjord3D-LAN"):
    try:
        origin = urlsplit(request.headers.get("Origin", ""))
        return (request.is_json and request.headers.get(header) == "1"
                and request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
                and not (origin.path or origin.query or origin.fragment or origin.username is not None)
                and origin.netloc.lower() == request.host.lower()
                and (origin.scheme == "https" or (origin.scheme == "http" and origin.hostname in
                                                  ("localhost", "127.0.0.1", "::1"))))
    except ValueError:
        return False


@contextmanager
def dispatching(db, serial):
    """Keep mutations exclusive across accounts and Gunicorn workers.

    Commit the lease before network I/O. Other printers can still be controlled
    and an interrupted worker cannot leave the device permanently locked.
    """
    lease, now = secrets.token_hex(16), int(time.time())
    db.execute("DELETE FROM lan_dispatch WHERE expires<=?", (now,))
    acquired = db.execute("INSERT OR IGNORE INTO lan_dispatch VALUES(?,?,?)",
                          (serial, lease, now + 1800)).rowcount
    db.commit()
    if not acquired:
        raise ValueError("En anden handling på printeren er i gang.")
    try:
        yield lease
    finally:
        db.rollback()
        db.execute("DELETE FROM lan_dispatch WHERE serial=? AND lease=?", (serial, lease))
        db.commit()


def probe_camera(config):
    if not config["pins"].get("322"):
        return "Kameraets certifikat mangler. Tjek LAN Only Liveview og TCP 322, og test igen."
    try:
        with closing(camera.frames(config, 8)) as stream:
            if next(stream, None):
                return None
    except camera.CameraError as exc:
        return exc.issue
    except TimeoutError:
        pass
    except OSError:
        return "Kameraforbindelsen blev afbrudt. Luk andre kameravisninger, og test igen."
    except Exception:
        # Never expose credentials, packet contents or raw decoder errors.
        return "Fjord3D kunne ikke behandle kameraets videosvar."
    return "Kameraet leverede ikke et billede i tide. Luk andre kameravisninger, og test igen."


def diagnostics(config):
    """Only subscribe/request current status, read the PA table and one frame."""
    checks = dict(contact=True, auth=None, status=None, camera=None, calibration=None,
                  transfer="990" in config["pins"])
    try:
        report = lan.exchange(config)
        checks.update(auth=True, status=bool(report.get("state")))
    except lan.LoginError as exc:
        checks["auth"] = False
        return dict(checks=checks, reason=str(exc))
    except lan.MissingStatus as exc:
        checks.update(auth=True, status=False)
        return dict(checks=checks, reason=str(exc))
    except ValueError as exc:
        checks["status"] = False
        return dict(checks=checks, reason=str(exc) if type(exc) is ValueError else "Kontrollér forbindelsen.")
    except OSError:
        checks["contact"] = False
        return dict(checks=checks, reason="Ingen kontakt. Kontrollér IP og LAN Only på printeren.")
    if not checks["status"]:
        return dict(checks=checks, reason="Mangler printerstatus. Kontrollér serienummer og Developer Mode.")
    if not config["model"]:
        detected = report.get("printer_model", "")
        if detected not in MODELS:
            checks["status"] = False
            if detected.startswith("Bambu Lab "):
                return dict(checks=checks, reason="Printermodellen understøttes ikke.")
            return dict(checks=checks, needs_model=True, reason="Vælg printermodel, og test igen.")
        config["model"] = detected
    with ThreadPoolExecutor(max_workers=1) as pool:
        frame = pool.submit(probe_camera, config)
        try:
            rows = lan.history(config, report)
            checks["calibration"] = True
            checks["readings"] = len(rows)
        except (OSError, ValueError, KeyError, TypeError):
            checks["calibration"] = False
        issue = frame.result()
        checks["camera"] = issue is None
        if issue:
            checks["camera_issue"] = issue
    return dict(checks=checks, status=report)


def setup(db, owner, serial, action, data):
    name = data.get("name", "")
    if not isinstance(name, str) or not name.isprintable() or len(name.strip()) > 60:
        raise ValueError("Brug et printernavn på højst 60 tegn.")
    name = name.strip()
    if action == "pair":
        if data.get("confirmed") is not True:
            raise ValueError("Bekræft forbindelsen, før den gemmes.")
        with dispatching(db, serial):
            return dict(printer=store.pair(db, owner, serial, data.get("token"), name))
    if action == "discard":
        db.execute("DELETE FROM lan_tickets WHERE owner=? AND serial=? AND action='pair' AND token=?",
                   (owner, serial, str(data.get("token"))))
        db.commit()
        return {}
    previous = None
    if data.get("editing") is True:
        previous = store.connection(db, owner, serial)
    elif db.execute("SELECT 1 FROM lan_connections WHERE owner=? AND serial=?", (owner, serial)).fetchone():
        raise ValueError("Serienummeret er allerede tilsluttet. Vælg Redigér på printeren.")
    host = lan.address(data.get("host") or (previous and previous["host"]))
    model = previous["model"] if previous else data.get("model") or studio_models()[0].get(serial[:3], "")
    if model:
        verify_model(serial, model)
    if previous and not name:
        name = previous["name"]
    if action == "probe":
        pins = lan.certificates(host)
        if not pins.get("8883"):
            raise ValueError("Ingen kontakt til printeren. Tjek IP, LAN Only, Developer Mode og netværket.")
        changed = bool(previous and pins != previous["pins"])
        return dict(pins=pins, changed=changed)
    pins = data.get("pins")
    if (data.get("verified") is not True or not isinstance(pins, dict) or not pins.get("8883")
            or any(k not in {"8883", "990", "322"} or not isinstance(v, str)
                   or not re.fullmatch("[0-9a-f]{64}", v) for k, v in pins.items())):
        raise ValueError("Kontrollér printerens certifikater først.")
    code = data.get("code")
    if previous and not code and pins == previous["pins"] and host == previous["host"]:
        code = previous["code"]
    if not isinstance(code, str) or not re.fullmatch("[A-Za-z0-9]{6,32}", code):
        raise ValueError("Indtast den aktuelle LAN-kode. Ved ændret IP eller certifikat skal den indtastes igen.")
    config = dict(serial=serial, host=host, model=model, name=name, code=code, pins=pins)
    # Verify optional channel pins as well. A failing camera cannot block MQTT.
    current = lan.certificates(host)
    if current.get("8883") != pins["8883"]:
        raise ValueError("Printerens certifikat har ændret sig. Kontrollér IP og test igen.")
    config["pins"] = {k: v for k, v in pins.items() if current.get(k) == v}
    result = diagnostics(config)
    if result["checks"]["camera"] is False and current.get("322") != pins.get("322"):
        result["checks"]["camera_reverify"] = True
        if current.get("322"):
            result["checks"]["camera_issue"] = "Kameraets certifikat skal godkendes. Vælg Test igen."
    if result["checks"]["status"]:
        config["name"] = name or result["status"].get("printer_name") or config["model"]
        result.update(name=config["name"], model=config["model"])
        result["token"] = store.issue(db, owner, serial, "pair", config, 600)
    return result


def view(config):
    if "322" not in config["pins"]:
        raise ValueError("Aktivér LAN Only Liveview, og test igen under Redigér.")
    def stream():
        if not _streams.acquire(False):
            return
        try:
            with closing(camera.frames(config)) as feed:
                for frame in feed:
                    yield len(frame).to_bytes(4, "big") + frame
        except Exception:
            # The client closes its stream on navigation or retries a lost camera.
            return
        finally:
            _streams.release()
    return Response(stream(), mimetype="application/octet-stream",
                    headers={"X-Accel-Buffering": "no", "Cache-Control": "private, no-store"})


def calibration(db, owner, config, action, data):
    report = lan.exchange(config)
    try:
        rows = lan.history(config, report)
    except (ValueError, KeyError, OSError, TypeError):
        if action == "save":
            raise ValueError("Printeren svarede ikke med en gyldig tabel. Ingen værdier er gemt.") from None
        active = []
        for slot in report["slots"]:
            if slot.get("k") is None:
                continue
            pos = slot.get("position")
            if pos is None and config["model"] in DUAL:
                pos = slot.get("extruder")
            candidates = [t for t in report.get("nozzles", []) if t["position"] == pos]
            row = dict(slot)
            if len(candidates) == 1:
                tool = candidates[0]
                row.update(position=pos, tool=tool["label"], diameter=tool["diameter"], flow=tool["flow"])
            active.append(row)
        return dict(source="active" if active else "unavailable", active=active, tools=report.get("nozzles", []),
                    reason="Ingen adgang til den gemte tabel. Kontrollér Developer Mode og firmware.")
    if action == "save":
        if data.get("confirmed") is not True:
            raise ValueError("Bekræft de viste K-værdier først.")
        store.save_table(db, owner, config, rows, data.get("fingerprint"), report.get("cali_version"))
    return dict(source="table", rows=rows, fingerprint=store.fingerprint(rows),
                tools=report.get("nozzles", []), version=report.get("cali_version"))


def check_assignment(db, owner, data, materials, model):
    if not isinstance(data, dict) or not re.fullmatch("[A-Z0-9]{8,32}", str(data.get("serial", ""))):
        raise ValueError("Vælg en tilsluttet printer.")
    if not same_origin():
        raise ValueError("Genåbn Fjord3D via HTTPS, og kontrollér filamenterne igen.")
    try:
        printer = store.connection(db, owner, data["serial"])
        if printer["model"] != model:
            raise ValueError("Printerprofilen passer ikke til den tilsluttede printer.")
        report = lan.exchange(printer)
    except (InvalidToken, OSError, KeyError, TypeError, ValueError):
        raise filaments.Changed("Kunne ikke kontrollere printeren. Synkronisér igen.") from None
    result = filaments.verify_match(printer, report, data, materials, model)
    return dict(owner=owner, serial=printer["serial"], choices=result)


def recheck_assignment(db, assignment, model):
    """A queued job may outlive the spool arrangement the user confirmed."""
    try:
        printer = store.connection(db, assignment["owner"], assignment["serial"])
        if printer["model"] != model or printer["serial"] != assignment["serial"] or not assignment["choices"]:
            raise ValueError
        report = lan.exchange(printer)
        live = filaments.inventory(printer, report)
        for selected in assignment["choices"]:
            if not any(filaments.choice(s, selected["tool"]["position"]) == selected
                       for s in live["spools"]):
                raise ValueError
    except (InvalidToken, OSError, KeyError, TypeError, ValueError):
        raise filaments.Changed("Spoler eller dyser kunne ikke bekræftes ved start. Opdatér printerstatus og match igen.") from None


def job_state(report):
    return {k: report.get(k) for k in ("job", "state", "lights")}


def control(db, owner, config, data):
    serial = config["serial"]
    with dispatching(db, serial):
        config = store.connection(db, owner, serial)
        snapshot = store.consume_status(db, owner, config, data.get("token"))
        current = lan.exchange(config)
        if snapshot != job_state(current):
            raise ValueError("Job eller printerstatus er ændret. Hent status igen.")
        return lan.control(config, data.get("action"), current, data.get("confirmed"))


def _copy(a, db, fid, stream):
    if type(fid) is not int or not 0 < fid < 2**63:
        raise ValueError("Vælg en printfil.")
    row = db.execute("SELECT f.*, s.sha256 FROM files f JOIN slice_artifacts s "
                     "ON f.id=s.file_id WHERE f.id=?", (fid,)).fetchone()
    if not row or not a.user_can_access_file(current_user, row, "upload"):
        raise ValueError("Vælg et nyt slicerresultat med skriveadgang.")
    with a.file_disk_path(row).open("rb") as source:
        shutil.copyfileobj(source, stream)
    if digest(stream) != row["sha256"]:
        raise ValueError("Filen er ændret. Slice igen.")
    return row


def printing(a, db, owner, config, data, action):
    serial = config["serial"]
    if "990" not in config["pins"]:
        raise ValueError("Filoverførsel er ikke tilsluttet. Tjek Developer Mode og test igen under Redigér.")
    with tempfile.TemporaryFile() as copy:
        fid = data.get("file_id")
        row = _copy(a, db, fid, copy)
        plate = lan.inspect_plate(copy)
        if config["model"] != plate["model"]:
            raise ValueError("Printermodellen matcher ikke printfilen.")
        if action == "plan":
            saved = filaments.saved_choices(db, fid, owner, config)
            if saved:
                plate["preferred"] = [s["tool"]["position"] for s in saved]
            elif db.execute("SELECT 1 FROM slice_nozzle_reports WHERE file_id=?", (fid,)).fetchone():
                raise ValueError("Dyser og spoler er ikke bekræftet på denne printer. Vælg den under Opsætning, og slice pladen igen.")
            report = lan.exchange(config)
            lan.check_storage(config, report)
            lan.resolve_groups(config, plate)
            lan.check_hardware(plate, report)
            title = re.sub(r"(?i)(?:\.gcode)?\.3mf$", "", row["filename"])
            plate["job_name"] = re.sub(r"[^\w .()-]+", " ", title).strip(" .")[:60]
            for m in plate["materials"]:
                if m:
                    m["compatible"] = [[s["unit"], s["slot"]] for s in report["slots"] if lan.suitable(plate, m, s)]
            token = store.issue(db, owner, serial, "plan", dict(
                file_id=fid, filename=row["filename"], digest=row["sha256"], slots=report["slots"], plate=plate,
                printer=store.fingerprint(config)))
            suggestion = filaments.restore(saved, config, report, plate, lan.mapping(plate, report["slots"]))
            return dict(status=report, plate=plate, filename=row["filename"], token=token, **suggestion)
        if (data.get("confirmed") is not True or data.get("empty") is not True or
                data.get("bed") != plate["bed"] or "choices" not in data or data.get("md5") != plate["md5"]):
            raise ValueError("Bekræft den viste fil, den korrekte tomme plade og printstart.")
        with dispatching(db, serial) as lease:
            config = store.connection(db, owner, serial)
            token = data.get("token")
            plan = store.claim(db, owner, serial, "plan", token)
            if (plan["file_id"] != fid or plan["filename"] != row["filename"] or plan["digest"] != row["sha256"] or
                    plan["printer"] != store.fingerprint(config)):
                raise ValueError("Printfilen eller forbindelsen er ændret. Gennemgå igen.")
            total = copy.seek(0, 2)
            db.execute("INSERT INTO lan_transfers VALUES(?,?,?,?,?)",
                       (owner, token, int(time.time()) + 1800, 0, total))
            db.commit()  # spend the token before any upload, including a failed one
            updated = 0

            def progress(sent):
                nonlocal updated
                now = time.monotonic()
                if sent == total or now - updated > 0.6:
                    if not db.execute("UPDATE lan_dispatch SET expires=? WHERE serial=? AND lease=?",
                                      (int(time.time()) + 1800, serial, lease)).rowcount:
                        raise ValueError("Overførslen er udløbet. Gennemgå printet igen.")
                    db.execute("UPDATE lan_transfers SET sent=? WHERE owner=? AND token=?", (sent, owner, token))
                    db.commit()
                    updated = now

            receipt = {}
            result = lan.send(config, copy, plan["plate"], data["choices"], plan["slots"], progress,
                              receipt=receipt)
            if receipt:
                # The command already succeeded. A missing preview must never
                # cause the client to retry a print.
                try:
                    with db:
                        db.execute("INSERT OR REPLACE INTO lan_job_preview VALUES(?,?,?,?,?)",
                                   (owner, serial, receipt["archive"], fid, row["sha256"]))
                except sqlite3.Error:
                    a.app.logger.warning("Could not link the local print preview")
            return result


def job_thumbnail(a, db, owner, serial, report):
    """Only show the accepted file for this printer, with current file permissions."""
    archive = report.pop("archive", "")
    if not archive or report.get("state") == "IDLE":
        return ""
    row = db.execute(
        "SELECT f.* FROM lan_job_preview p JOIN files f ON f.id=p.file_id "
        "JOIN slice_artifacts s ON s.file_id=f.id AND s.sha256=p.digest "
        "WHERE p.owner=? AND p.serial=? AND p.archive=?", (owner, serial, archive)).fetchone()
    if row and a.user_can_access_file(current_user, row, "view") and row["thumb_rel"]:
        return a._thumb_url_for_row(row, "api_file_thumb", file_id=row["id"])
    return ""


def route(a, db, owner, action, data):
    if action == "list":
        return dict(printers=store.connections(db, owner))
    if action == "history":
        return dict(groups=store.history(db, owner), filaments=stock_names())
    if action == "delete-history":
        row_id = data.get("id")
        if type(row_id) is not int or not 0 < row_id < 2**63 or data.get("confirmed") is not True:
            raise ValueError("Bekræft sletningen af den gemte tabel.")
        table = "bambu_calibrations" if data.get("legacy") is True else "lan_readings"
        db.execute(f"DELETE FROM {table} WHERE id=? AND owner=?", (row_id, owner))
        db.commit()
        return {}
    if action == "progress":
        row = db.execute("SELECT sent,total FROM lan_transfers WHERE owner=? AND token=? AND expires>?",
                         (owner, str(data.get("token")), int(time.time()))).fetchone()
        return dict(sent=row[0], total=row[1]) if row else dict(sent=0, total=0)

    if action == "discover":
        if not _discovery.acquire(blocking=False):
            raise ValueError("En søgning er allerede i gang.")
        try:
            printers = lan.discover()
            models, _ = studio_models()
            for printer in printers:
                printer["model"] = models.get(printer["serial"][:3], "Bambu Lab")
            return dict(printers=printers)
        finally:
            _discovery.release()

    serial = str(data.get("serial", "")).strip().upper()
    if not re.fullmatch("[A-Z0-9]{8,32}", serial):
        raise ValueError("Ugyldigt serienummer.")
    if action in ("probe", "test", "pair", "discard"):
        return setup(db, owner, serial, action, data)
    if action == "forget":
        if data.get("confirmed") is not True:
            raise ValueError("Bekræft fjernelse af printeren.")
        with dispatching(db, serial):
            db.execute("DELETE FROM lan_connections WHERE owner=? AND serial=?", (owner, serial))
            db.execute("DELETE FROM lan_slice_assignments WHERE owner=? AND serial=?", (owner, serial))
            db.execute("DELETE FROM lan_job_preview WHERE owner=? AND serial=?", (owner, serial))
            db.execute("DELETE FROM lan_tickets WHERE owner=? AND serial=?", (owner, serial))
            db.commit()
            return {}
    config = store.connection(db, owner, serial)
    if action == "notify":
        db.execute("UPDATE lan_connections SET notify=? WHERE serial=? AND owner=?",
                   (data.get("enabled") is True, serial, owner))
        db.commit()
        return {}
    if action == "status":
        report = lan.exchange(config)
        token = store.status_token(owner, config, job_state(report))
        report["thumbnail"] = job_thumbnail(a, db, owner, serial, report)
        filaments.describe_routes(config["model"], report)
        return dict(status=report, token=token)
    if action == "retest":
        result = diagnostics(config)
        if result["checks"]["camera"] is False and not config["pins"].get("322"):
            result["checks"]["camera_issue"] = "Kameraets certifikat mangler. Vælg Redigér, og godkend certifikatet."
        return result
    if action == "filaments":
        return filaments.inventory(config, lan.exchange(config))
    if action == "camera":
        return view(config)
    if action == "control":
        return control(db, owner, config, data)
    if action in ("calibrations", "save"):
        return calibration(db, owner, config, action, data)
    if action in ("plan", "print"):
        return printing(a, db, owner, config, data, action)
    raise ValueError("Ukendt handling.")


def register(a):
    a.app.jinja_env.globals["lan_models"] = MODELS

    @a.app.get("/api/slice/lan/art/<model>.png")
    @login_required
    def printer_art(model):
        if not current_user.is_admin:
            abort(403)
        # These illustrations ship with Studio in the release image. No
        # uploaded preset, printer report or network URL can supply an asset.
        root = bambu_report.PRINTERS.parent
        if model == "hotend":
            asset = root / "web/device_page_html/assets/rack_hotend_job_preview.png"
        elif model in MODELS:
            asset = root / "profiles/BBL" / (model + "_cover.png")
            name = _PRINTER_IMAGES.get(model.removeprefix("Bambu Lab "))
            if name:
                preview = root / "images" / name
                if not preview.is_symlink() and preview.is_file():
                    asset = preview
        else:
            abort(404)
        if asset.is_symlink() or not asset.is_file():
            abort(404)
        response = send_file(asset, mimetype="image/png", max_age=86400)
        response.cache_control.public = False
        response.cache_control.private = True
        return response

    @a.app.after_request
    def private_printer_data(response):
        if request.endpoint == "printer":
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @a.app.route("/api/slice/lan/<action>", methods=["GET", "POST"])
    @login_required
    def printer(action):
        if not current_user.is_admin:
            return jsonify(ok=False, error="Ingen adgang."), 403
        if request.method == "POST":
            if action not in _ACTIONS or not same_origin():
                return jsonify(ok=False, error="Brug Fjord3D via HTTPS og prøv igen."), 403
            if (request.content_length or 0) > 16384:
                return jsonify(ok=False, error="For mange printerdata."), 413
            body = request.stream.read(16385)
            if len(body) > 16384:
                return jsonify(ok=False, error="For mange printerdata."), 413
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                data = None
            if not isinstance(data, dict):
                return jsonify(ok=False, error="Ugyldige data."), 400
        elif action in ("list", "history"):
            data = {}
        else:
            return jsonify(ok=False, error="Ugyldig handling."), 405
        try:
            with closing(a.get_conn()) as db:
                result = route(a, db, int(current_user.id), action, data)
            return result if isinstance(result, Response) else jsonify(ok=True, **result)
        except lan.Uncertain as exc:
            return jsonify(ok=False, uncertain=True, error=str(exc)), 504
        except InvalidToken:
            return jsonify(ok=False, error="Forbindelsen kan ikke åbnes. Par printeren igen."), 409
        except ValueError as exc:
            error = str(exc) if type(exc) in (ValueError, lan.Refused, lan.LoginError, lan.MissingStatus) else "Ugyldigt printersvar."
            return jsonify(ok=False, error=error), 400
        except Exception:
            return jsonify(ok=False, error="Ingen forbindelse. Kontrollér printerens display og LAN-adgang."), 502
