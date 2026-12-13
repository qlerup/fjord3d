"""Admin-only LAN pairing, monitoring and explicit one-shot dispatch."""
import base64
from contextlib import closing
import hashlib
import json
import re
import shutil
import tempfile
import threading
import secrets
import time

from cryptography.fernet import Fernet
from flask import jsonify, request
from flask_login import login_required, current_user

import bambu_lan as lan

sending = threading.Lock()


def digest(stream):
    stream.seek(0)
    return hashlib.file_digest(stream, "sha256").hexdigest()


def register(a):
    @a.app.route("/api/slice/lan/<action>", methods=["GET", "POST"])
    @login_required
    def printer(action):
        if not current_user.is_admin:
            return jsonify(ok=False, error="Ingen adgang."), 403
        write = action in {"pair", "forget", "print", "plan"}
        if write != (request.method == "POST") or (write and not request.is_json):
            return jsonify(ok=False, error="Ugyldig handling."), 405
        data = request.get_json() if write else request.args
        if not isinstance(data, dict):
            return jsonify(ok=False, error="Ugyldige data."), 400
        try:
            with closing(a.get_conn()) as db:
                if action == "list":
                    return jsonify(ok=True, printers=[dict(serial=r[0], model=r[1]) for r in
                        db.execute("SELECT serial,model FROM lan_printers ORDER BY model,serial")])
                serial = str(data.get("serial", "")).strip().upper()
                if not re.fullmatch("[A-Z0-9]{8,32}", serial):
                    raise ValueError("Ugyldigt serienummer.")
                key = hashlib.sha256(("Fjord3D LAN " + str(a.app.secret_key)).encode()).digest()
                cipher = Fernet(base64.urlsafe_b64encode(key))
                if action == "forget":
                    db.execute("DELETE FROM lan_printers WHERE serial=?", (serial,))
                    db.commit()
                    return jsonify(ok=True)
                if action == "pair":
                    host = lan.address(data.get("host"))
                    pins = lan.certificates(host)
                    if "pins" not in data:
                        return jsonify(ok=True, pins=pins)
                    if data["pins"] != pins:
                        raise ValueError("Printerens certifikat har ændret sig.")
                    model = data.get("model")
                    models = a._slice_machine_catalog(a._read_bambustudio_profiles())
                    if model not in {m["model"] for m in models.values()}:
                        raise ValueError("Ukendt printermodel.")
                    code = data.get("code")
                    if not isinstance(code, str) or not re.fullmatch("[A-Za-z0-9]{6,32}", code):
                        raise ValueError("Ugyldig LAN-kode.")
                    config = dict(host=host, serial=serial, model=model, pins=pins, code=code)
                    lan.exchange(config)
                    db.execute("INSERT OR REPLACE INTO lan_printers VALUES (?,?,?)",
                               (serial, model, cipher.encrypt(json.dumps(config).encode())))
                    db.commit()
                    return jsonify(ok=True)
                stored = db.execute("SELECT config FROM lan_printers WHERE serial=?", (serial,)).fetchone()
                if not stored or action not in ("status", "plan", "print"):
                    raise ValueError("Vælg en parret printer.")
                config = json.loads(cipher.decrypt(stored[0]))
                if action == "status":
                    return jsonify(ok=True, status=lan.exchange(config))
                fid = int(data.get("file_id", 0))
                row = db.execute("SELECT f.*, s.sha256 FROM files f JOIN slice_artifacts s "
                                 "ON f.id=s.file_id WHERE f.id=?", (fid,)).fetchone()
                if not row or not a.user_can_access_file(current_user, row, "upload"):
                    raise ValueError("Vælg et nyt slicerresultat med skriveadgang.")
                with tempfile.TemporaryFile() as copy:
                    with a.file_disk_path(row).open("rb") as source:
                        shutil.copyfileobj(source, copy)
                    if digest(copy) != row["sha256"]:
                        raise ValueError("Filen er ændret. Slice igen.")
                    plate = lan.inspect_plate(copy)
                    if config["model"] != plate["model"]:
                        raise ValueError("Printermodellen matcher ikke printfilen.")
                    if action == "plan":
                        status = lan.exchange(config)
                        token = secrets.token_urlsafe(24)
                        db.execute("INSERT OR REPLACE INTO lan_print_plans VALUES (?,?,?,?,?,?)",
                                   (serial, token, current_user.id, row["sha256"],
                                    int(time.time()) + 300, json.dumps(status["slots"])))
                        db.commit()
                        return jsonify(ok=True, status=status, plate=plate, token=token,
                                       choices=lan.mapping(plate, status["slots"]))
                    if data.get("confirmed") is not True or "choices" not in data or data.get("md5") != plate["md5"]:
                        raise ValueError("Bekræft den aktuelle fil og en tom plade først.")
                    if not sending.acquire(False):
                        raise ValueError("En anden afsendelse er i gang.")
                    try:
                        claim = db.execute(
                            "DELETE FROM lan_print_plans WHERE serial=? AND token=? AND owner=? "
                            "AND digest=? AND expires>? RETURNING slots",
                            (serial, str(data.get("token")), current_user.id, row["sha256"], int(time.time()))
                        ).fetchone()
                        db.commit()
                        if not claim:
                            raise ValueError("Tjek printfil og AMS igen. Planen er udløbet eller brugt.")
                        return jsonify(ok=True, **lan.send(config, copy, plate, data["choices"], json.loads(claim[0])))
                    finally:
                        sending.release()
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except Exception:
            return jsonify(ok=False, error="Kontrollér printer, LAN-adgang og jobstatus før nyt forsøg."), 502
