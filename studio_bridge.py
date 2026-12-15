"""Access to the isolated, single-user official Studio client. No public remote desktop."""
from contextlib import closing
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
import json
import os
import re
import secrets
import shutil
import socket
import tempfile
import time
from xml.etree import ElementTree
import zipfile

from flask import Response, current_app, jsonify, request, session
from flask_login import current_user, login_required

from bambu_cloud import cloud_origin
from printer_api import digest


SOCKET = "/run/fjord3d-studio/studio.sock"
MAX_ARCHIVE = 512 * 1024 * 1024
NOT_RUNNING = "Bambu-panelet er ikke tilgængeligt. Kontrollér serverens Studio-tjeneste."


class StudioConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)


def print_copy(source, output):
    """Studio enters print preview only when the project has no editable objects.
    Preserve the verified G-code, checksums, plate metadata and configuration
    byte-for-byte, removing only the project geometry and its references.
    """
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED,
                                                       compresslevel=2) as dst:
        if "Metadata/plate_1.gcode" not in src.namelist():
            raise ValueError("Ingen færdigslicet plade i denne fil.")
        for entry in src.infolist():
            name = entry.filename
            if name.startswith(("3D/_rels/", "3D/Objects/")):
                continue
            if name == "3D/3dmodel.model":
                data = src.read(entry)
                pos = data.find(b"<resources>")
                if pos < 0:
                    raise ValueError("Ukendt Studio-format. Slice igen.")
                dst.writestr(name, data[:pos] + b"<resources/><build/></model>")
            elif name == "Metadata/model_settings.config":
                root = ElementTree.fromstring(src.read(entry))
                for parent in (root, *root.findall("plate")):
                    for child in list(parent):
                        if child.tag in ("object", "model_instance", "assemble"):
                            parent.remove(child)
                dst.writestr(name, ElementTree.tostring(root, encoding="utf-8", xml_declaration=True))
            else:
                with src.open(entry) as before, dst.open(name, "w") as after:
                    shutil.copyfileobj(before, after, 1024 * 256)


def prepare(a, fid, output):
    with closing(a.get_conn()) as db:
        row = db.execute("SELECT f.*, s.sha256 FROM files f JOIN slice_artifacts s "
                         "ON f.id=s.file_id WHERE f.id=?", (fid,)).fetchone()
    if not row or not a.user_can_access_file(current_user, row, "upload"):
        raise ValueError("Vælg en færdig printfil fra Fjord3D med skriveadgang.")
    with tempfile.TemporaryFile() as copy:
        with a.file_disk_path(row).open("rb") as src:
            if os.fstat(src.fileno()).st_size > MAX_ARCHIVE:
                raise ValueError("Printfilen er større end 512 MB.")
            shutil.copyfileobj(src, copy, 1024 * 256)
        if digest(copy) != row["sha256"]:
            raise ValueError("Filen er ændret. Slice igen.")
        print_copy(copy, output)
    return row["sha256"]


class PanelError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _send(action, owner, view="", payload=b"", length=0, plate="-", headers=None):
    timeout = {"open": 40, "switch": 46, "connect": 64, "calibrations": 15,
               "device": 25, "calibration": 25, "sync": 35, "print": 52, "printers": 18, "logout": 1.5}.get(action, 8)
    with closing(StudioConnection("localhost", timeout=timeout)) as client:
        client.request("POST", "/" + action, payload, {"Content-Length": str(length),
                                                       "X-Owner": owner, "X-View": view, "X-Plate": plate})
        reply = client.getresponse()
        data = reply.read(5_000_000)
        if headers is not None:
            stage = reply.getheader("X-Studio-Stage")
            if stage in ("setup", "install", "downloading", "login", "profiles", "ready", "calibration",
                         "saved", "print", "tip", "review_closed"):
                headers["X-Studio-Stage"] = stage
            bounds = reply.getheader("X-Studio-Region", "")
            if re.fullmatch(r"[0-9]{1,4}(,[0-9]{1,4}){3}", bounds):
                headers["X-Studio-Region"] = bounds
        if reply.status == 409:
            raise PanelError("En anden bruger har Bambu-panelet åbent. Prøv senere.", 409)
        if reply.status == 410:
            raise PanelError("Bambu-sessionen er afsluttet. Åbn panelet igen.", 410)
        if reply.status == 412:
            raise PanelError("Bambu-panelet er åbent i en anden fane.", 412)
        if reply.status == 423:
            raise PanelError("Afslut den aktive Bambu-session, før du skifter plade.", 423)
        if reply.status == 204:
            return None
        if reply.status != 200:
            raise PanelError(NOT_RUNNING, 503)
        return data


def _identity(nonce):
    # This opaque identifier never reaches the browser or a URL.
    return hmac.new(str(current_app.secret_key).encode(),
                    f"Studio {current_user.id} {nonce}".encode(), hashlib.sha256).hexdigest()


def end_session():
    nonce = session.pop("studio_session", None)
    if nonce:
        # Revoking access to the panel must never prevent web logout.
        try:
            _send("logout", _identity(nonce))
        except (OSError, HTTPException, PanelError):
            pass


def _studio_action(owner, view, action, body):
    payload = b""
    if action in ("sync", "device", "calibration"):
        args = {k: body.get(k, "") for k in ("printer", "side")}
        if (args["side"] not in ("", "left", "right") or not isinstance(args["printer"], str)
                or len(args["printer"]) > 96):
            raise ValueError("Vælg printer og dyse.")
        payload = json.dumps(args).encode()
    raw = _send(action, owner, view, payload, len(payload))
    data = json.loads(raw or b"{}")
    if isinstance(data, dict) and (
            data.get("status") in ("login", "device", "calibration", "setup", "print", "printers", "tip")
            or action in ("profiles", "connect", "printers", "print") and data.get("status") == "profiles"
            or action == "profiles" and data.get("status") == "ready"):
        return data
    if not isinstance(data, dict) or not data.get("results"):
        messages = {
            "plate": "Printvinduet kunne ikke åbnes. Kontrollér pladen i Bambu-panelet.",
            "select": "Kontrollér den valgte printer i Bambu-panelet, og vælg Flow Dynamics.",
            "login": "Log ind via Forbind Bambu først.",
            "profiles": "Bambus spørgsmål om profiler kunne ikke genkendes. Åbn Bambu-panelet for at fortsætte.",
            "profile_button": "Bambus Ja-knap kunne ikke genkendes. Åbn Bambu-panelet for at fortsætte.",
            "install": "Åbn Bambu-panelet for at afslutte installationen af netværkspluginet.",
            "side": "Den valgte dyse er ikke tilgængelig på printeren.",
            "window": "Afslut den åbne dialog i Bambu-panelet, og prøv igen.",
            "label": "Bambu-visningen kunne ikke genkendes. Åbn panelet og kontrollér dit login.",
            "changed": "Bambu-visningen ændrede sig. Prøv igen, når den er klar.",
            "dialog": "Åbn Calibration → Flow Dynamics → Manage Result i Bambu-panelet.",
            "loading": "Vent på, at Bambu har hentet tabellen, og prøv igen.",
            "empty": "Ingen gemte K-værdier for den viste dyse.",
            "format": "Tabellen kunne ikke læses sikkert. Kontrollér visningen i Bambu-panelet.",
        }
        code = data.get("error") if isinstance(data, dict) else None
        raise PanelError(messages.get(code, "Bambu-tabellen er ikke tilgængelig. Prøv igen."), 422)
    # A user must see and confirm this exact table before it is saved.
    data["fingerprint"] = hashlib.sha256(raw).hexdigest()
    return data


def _history(a, action, body, table=None):
    owner = current_user.id
    with closing(a.get_conn()) as db:
        if action == "record":
            if table["fingerprint"] != body.get("fingerprint"):
                raise PanelError("Tabellen er ændret. Hent K-værdierne igen.", 409)
            printer, side, diameter = (body.get(key) for key in ("printer", "side", "diameter"))
            if (not isinstance(printer, str) or not 1 <= len(printer.strip()) <= 96
                    or not printer.isprintable()
                    or side not in ("left", "right", "single", "all", *"123456789")
                    or diameter not in ("0.2", "0.4", "0.6", "0.8")):
                raise ValueError("Vælg printer, dyse og diameter.")
            if ((table.get("side") in ("left", "right") and table["side"] != side
                 and not any(r.get("position") for r in table["results"]))
                    or (table.get("diameter") and table["diameter"] != diameter)):
                raise ValueError("Den valgte dyse passer ikke til tabellen.")
            if table.get("printer") and printer.strip() != table["printer"]:
                raise ValueError("Printernavnet passer ikke til tabellen.")
            if any(row.get("position") for row in table["results"]) and side != "all":
                raise ValueError("Vælg alle positioner for denne tabel.")
            db.execute("INSERT INTO bambu_calibrations (owner,printer,side,diameter,recorded,readings) "
                       "VALUES (?,?,?,?,?,?) ON CONFLICT(owner,printer,side,diameter) DO UPDATE SET "
                       "recorded=excluded.recorded, readings=excluded.readings",
                       (owner, printer.strip(), side, diameter, int(time.time()),
                        json.dumps(table["results"], ensure_ascii=False, allow_nan=False)))
            db.commit()
        elif action == "forget":
            row_id = body.get("id")
            if type(row_id) is not int or not 0 < row_id < 2**63:
                raise ValueError("Vælg et sæt K-værdier.")
            db.execute("DELETE FROM bambu_calibrations WHERE id=? AND owner=?", (row_id, owner))
            db.commit()
        groups = [dict(id=r["id"], printer=r["printer"], side=r["side"], diameter=r["diameter"],
                       recorded=r["recorded"], results=json.loads(r["readings"])) for r in db.execute(
            "SELECT * FROM bambu_calibrations WHERE owner=? ORDER BY recorded DESC,id DESC", (owner,))]
    return jsonify(ok=True, groups=groups)


def _handle(a, action, body):
    if action in ("history", "forget"):
        return _history(a, action, body)
    nonce = session.get("studio_session")
    if action == "session":
        active = False
        if nonce:
            try:
                active = _send("probe", _identity(nonce)) is None
            except PanelError as exc:
                if exc.status not in (409, 410):
                    raise
        return jsonify(ok=True, active=active)
    if action == "logout":
        end_session()
        return jsonify(ok=True)
    if action == "open":
        nonce = nonce or secrets.token_urlsafe(32)
        owner = _identity(nonce)
        view = secrets.token_hex(16)
        fid = body.get("file_id", 0)
        if type(fid) is not int or not 0 <= fid < 2**63:
            raise ValueError("Ugyldig printfil.")
        with tempfile.TemporaryFile() as archive:
            plate = prepare(a, fid, archive) if fid else "-"
            # Avoid transmitting the archive again on resume, or to a busy service.
            size = archive.tell() if _send("probe", owner, plate=plate) is not None else 0
            archive.seek(0)
            _send("open", owner, view, archive if size else b"", size, plate)
        session["studio_session"] = nonce
        return jsonify(ok=True, view=view)
    if not nonce:
        raise PanelError("Bambu-panelet er lukket.", 410)
    owner = _identity(nonce)
    view = body.get("view")
    if not isinstance(view, str) or not re.fullmatch("[0-9a-f]{32}", view):
        raise ValueError("Ugyldigt panel.")
    if action == "switch":
        fid = body.get("file_id")
        if type(fid) is not int or not 0 < fid < 2**63 or body.get("confirmed") is not True:
            raise ValueError("Bekræft skift af plade.")
        with tempfile.TemporaryFile() as archive:
            plate = prepare(a, fid, archive)
            size = archive.tell()
            archive.seek(0)
            _send("switch", owner, view, archive, size, plate)
        return jsonify(ok=True, view=view)
    if action == "frame":
        focus = body.get("focus")
        payload = json.dumps({"events": body.get("events", []),
                              "focus": focus if focus in ("print", "device", "calibration", "tip") else "",
                              "login_only": body.get("login_only") is True}, ensure_ascii=True).encode()
        headers = {}
        data = _send("frame", owner, view, payload, len(payload), headers=headers)
        if data is None:
            return Response(status=204, headers=headers)
        if not data.startswith(b"\xff\xd8"):
            raise PanelError(NOT_RUNNING, 503)
        return Response(data, mimetype="image/jpeg", headers=headers)
    if action in ("connect", "profiles", "device", "calibration", "calibrations", "sync", "record", "print", "printers"):
        result = _studio_action(owner, view, "calibrations" if action == "record" else action, body)
        if action == "record":
            return _history(a, action, body, result)
        return jsonify(ok=True, **result)
    if action == "close":
        _send("close", owner, view)
        session.pop("studio_session", None)
        return jsonify(ok=True)
    raise ValueError("Ugyldig handling.")


def register(a):
    @a.app.post("/api/slice/studio/<action>")
    @login_required
    def studio_session(action):
        if not current_user.is_admin or not cloud_origin():
            return jsonify(ok=False, error="Bambu-panelet kræver HTTPS og administratoradgang."), 403
        if not 1 <= (request.content_length or 0) <= 8192:
            return jsonify(ok=False, error="Ugyldig forespørgsel."), 400
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(ok=False, error="Ugyldig forespørgsel."), 400
        try:
            response = _handle(a, action, body)
            response.headers["Cache-Control"] = "no-store"
            return response
        except PanelError as exc:
            return jsonify(ok=False, error=str(exc)), exc.status
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except (OSError, HTTPException, zipfile.BadZipFile, ElementTree.ParseError):
            return jsonify(ok=False, error=NOT_RUNNING), 503
