"""Read-only Bambu Cloud telemetry for a signed-in admin.

Only a user's own bound devices can be queried. The official Studio service
handles print authorization and transfer separately.
"""
import base64
from contextlib import closing
import hashlib
import hmac
import json
import math
import re
import secrets
import ssl
import time
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, jsonify, request, session
from flask_login import current_user, login_required
import paho.mqtt.client as mqtt
import requests

import bambu_lan


class CloudError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


EXPIRED = "Bambu-login er udløbet. Log ind igen."
UNAVAILABLE = "Bambu Cloud svarer ikke. Prøv igen senere."
REJECTED = "Printeren afviste forespørgslen. Brug Bambu-panelet, hvis din firmware kræver godkendelse."
NO_REPLY = "Intet svar fra printeren. Kontrollér status i Bambu-panelet."
API = "https://api.bambulab.com/v1/"


def _request(path, *, token=None, body=None):
    """Fixed destinations only. Never return raw upstream errors or tokens to the browser."""
    headers = {"User-Agent": "Fjord3D/1.0", "X-BBL-Client-Name": "Fjord3D",
               "X-BBL-Client-Type": "slicer", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with requests.Session() as client:
            client.trust_env = False
            response = client.request("GET" if body is None else "POST", API + path,
                                      json=body, headers=headers, timeout=(4, 8), allow_redirects=False)
        if response.status_code == 429:
            raise CloudError("For mange forespørgsler til Bambu. Vent et øjeblik.", 429)
        if response.status_code == 401 and token:
            raise CloudError(EXPIRED, 401)
        if response.status_code == 403:
            raise CloudError("Bambu Cloud afviste adgangen. Brug Bambu-panelet til at logge ind.", 403)
        if response.status_code == 400 and body:
            raise CloudError("Bambu afviste din mailadresse eller engangskode.", 400)
        if path == "user-service/user/sendemail/code" and 200 <= response.status_code < 300:
            # Bambu also returns an empty success response after delivery.
            if not response.content.strip() or "application/json" not in response.headers.get("Content-Type",""):
                return {}
            if response.json() in (None, True, ""):
                return {}
        if response.status_code != 200:
            raise CloudError(UNAVAILABLE)
        data = response.json()
        if not isinstance(data, dict) or data.get("code") not in (0, "0", None) or data.get("error"):
            raise CloudError("Bambu Cloud kunne ikke behandle forespørgslen.")
        return data
    except requests.exceptions.SSLError:
        raise CloudError("Den sikre forbindelse til Bambu kunne ikke bekræftes.") from None
    except (requests.RequestException, ValueError, OSError):
        raise CloudError(UNAVAILABLE) from None


def _text(value, size=120):
    return str(value)[:size] if type(value) in (str, int, float) else ""


def _number(value, low=0, high=100):
    if type(value) not in (int, float, str):
        return None
    try:
        n = float(value)
        if math.isfinite(n) and low <= n <= high:
            return n
    except (ValueError, OverflowError):
        pass
    return None


def devices(token):
    rows = _request("iot-service/api/user/bind", token=token).get("devices")
    if not isinstance(rows, list):
        raise CloudError(UNAVAILABLE)
    # The response may also contain LAN access codes. Explicitly select public fields.
    result = []
    for row in rows:
        if not isinstance(row, dict) or not re.fullmatch(r"[a-zA-Z0-9]{8,32}", str(row.get("dev_id"))):
            continue
        model = _text(row.get("dev_product_name") or row.get("dev_model_name"))
        result.append(dict(serial=row["dev_id"], name=_text(row.get("name")) or model,
                           online=row.get("online") is True, model=model,
                           state=_text(row.get("print_status")).upper(), job=_text(row.get("print_job"))))
    return result


def status_report(token, serial):
    """The only outbound MQTT message is a request for a full status report.
    Signed operations (including calibration history) belong to the official client.
    """
    uid = _text(_request("design-user-service/my/preference", token=token).get("uid"))
    if not re.fullmatch(r"\d{1,20}", uid):
        raise CloudError("Bambu Cloud returnerede intet bruger-id.")
    stream = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="fjord3d_" + secrets.token_hex(7),
                         clean_session=True, reconnect_on_failure=False)
    stream.tls_set_context(ssl.create_default_context())
    stream.username_pw_set("u_" + uid, token)
    stream.connect_timeout = 5
    topic = "device/" + serial
    seq = str(secrets.randbelow(900000) + 100000)
    payload = json.dumps({"pushing": {"command": "pushall", "sequence_id": seq}})
    answer = {}
    sent = False

    def connected(client, _, flags, reason, props):
        if reason.is_failure:
            raise CloudError(REJECTED)
        client.subscribe(topic + "/report", 0)

    def subscribed(client, _, mid, reasons, props):
        nonlocal sent
        if sent or not reasons or reasons[0].is_failure:
            raise CloudError(REJECTED)
        sent = True
        client.publish(topic + "/request", payload, qos=1)

    def received(client, _, msg):
        if not sent or msg.retain or msg.topic != topic + "/report" or len(msg.payload) > 2_000_000:
            return
        try:
            event = json.loads(msg.payload)
        except (ValueError, RecursionError):
            return
        body = event.get("print") if isinstance(event, dict) else None
        if not isinstance(body, dict):
            return
        if body.get("command") == "push_status":
            answer.update(body)

    stream.on_connect, stream.on_subscribe, stream.on_message = connected, subscribed, received
    deadline = time.monotonic() + 12
    try:
        stream.connect("us.mqtt.bambulab.com", 8883, keepalive=30)
        while time.monotonic() < deadline:
            if stream.loop(timeout=.5) != mqtt.MQTT_ERR_SUCCESS:
                break
            if "gcode_state" in answer and len(answer) > 10:
                return answer
    except (OSError, ValueError):
        pass
    finally:
        stream.disconnect()
    raise CloudError(NO_REPLY)


def device_status(report):
    """Include the current tray's K only if the printer reported a usable value."""
    result = bambu_lan.status(report)
    slots = {(s["unit"], s["slot"]): s for s in result["slots"]}
    for unit in (report.get("ams") or {}).get("ams", []):
        for tray in unit.get("tray", []):
            slot = slots.get((int(unit["id"]), int(tray["id"])))
            k = _number(tray.get("k"), 0, 1)
            if slot is not None and k:
                slot["k"] = k
    return result


def cloud_origin():
    # The front-end can be served over HTTPS behind a reverse proxy.
    try:
        origin = urlsplit(request.headers.get("Origin", ""))
    except ValueError:
        return False
    return (request.is_json and request.headers.get("X-Fjord3D-Cloud") == "1"
            and not (origin.path or origin.query or origin.fragment or origin.username is not None)
            and request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"
            and origin.netloc.lower() == request.host.lower()
            and (origin.scheme == "https" or (origin.scheme == "http" and origin.hostname in
                                              ("localhost", "127.0.0.1", "::1"))))


def _cipher(owner, nonce):
    key = hmac.digest(str(current_app.secret_key).encode(), f"Fjord3D cloud {owner} {nonce}".encode(), "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


def _client_id(nonce):
    return hashlib.sha256(nonce.encode()).hexdigest()


def _start_login(db, owner, email, now, send):
    if not isinstance(email, str) or not re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,40}", email):
        raise CloudError("Indtast mailadressen til din Bambu-konto.", 400)
    nonce = secrets.token_urlsafe(24)
    encrypted = _cipher(owner, nonce).encrypt(email.encode())
    changed = db.execute(
        "INSERT INTO bambu_cloud_sessions (owner,client,auth,expires,sent) VALUES (?,?,?,?,?) "
        "ON CONFLICT(owner) DO UPDATE SET client=excluded.client,auth=excluded.auth,expires=excluded.expires,"
        "sent=excluded.sent,attempts=0,checked=0 WHERE sent<=?",
        (owner, _client_id(nonce), encrypted, now + 600, now, now - 60)).rowcount
    db.commit()
    if not changed:
        raise CloudError("Vent et minut, før du beder om en ny kode.", 429)
    if send:
        _request("user-service/user/sendemail/code", body={"email": email, "type": "codeLogin"})
    session["bambu_client"] = nonce
    return dict(pending=True)


def _finish_login(db, identity, cipher, row, code, now):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{4,10}", code):
        raise CloudError("Indtast engangskoden fra Bambu.", 400)
    changed = db.execute("UPDATE bambu_cloud_sessions SET attempts=attempts+1 WHERE owner=? AND client=? "
                         "AND attempts BETWEEN 0 AND 4 AND expires>?", (*identity, now)).rowcount
    db.commit()
    if not changed:
        raise CloudError("Bed om en ny engangskode.", 400)
    email = cipher.decrypt(row["auth"]).decode()
    data = _request("user-service/user/login", body={"account": email, "code": code})
    token = data.get("accessToken")
    if not isinstance(token, str) or not token or len(token) > 16384:
        raise CloudError("Bambu kræver yderligere godkendelse. Brug Bambu-panelet.", 403)
    ttl = _number(data.get("expiresIn"), 1, 31536000)
    expires = now + min(86400, int(ttl or 86400))
    changed = db.execute("UPDATE bambu_cloud_sessions SET auth=?,expires=?,attempts=-1 WHERE owner=? AND client=? "
                         "AND attempts>=0 AND expires>?", (cipher.encrypt(token.encode()), expires, *identity, now)).rowcount
    db.commit()
    if not changed:
        raise CloudError(EXPIRED, 401)
    return dict(connected=True)


def _forget(db, identity):
    db.execute("UPDATE bambu_cloud_sessions SET auth=NULL,expires=0 "
               "WHERE owner=? AND client=?", identity)
    db.commit()
    session.pop("bambu_client", None)


def forget_session(db):
    _forget(db, (current_user.id, _client_id(session.get("bambu_client", ""))))


def _cloud(db, action, data):
    owner = current_user.id
    nonce = session.get("bambu_client", "")
    identity = (owner, _client_id(nonce))
    now = int(time.time())
    db.execute("DELETE FROM bambu_cloud_sessions WHERE expires<=? AND sent<=?", (now, now - 60))
    db.commit()
    if action in ("code","resume"):
        return _start_login(db, owner, data.get("email"), now, action == "code")
    if action == "logout":
        _forget(db, identity)
        return dict(connected=False)
    row = db.execute("SELECT * FROM bambu_cloud_sessions WHERE owner=? AND client=? AND expires>?",
                     (*identity, now)).fetchone()
    if action == "session":
        return dict(connected=bool(row and row["attempts"] < 0), pending=bool(row and row["attempts"] >= 0))
    if not nonce or not row:
        raise CloudError(EXPIRED, 401)
    cipher = _cipher(owner, nonce)
    if action == "login":
        return _finish_login(db, identity, cipher, row, data.get("code"), now)
    if row["attempts"] != -1:
        raise CloudError(EXPIRED, 401)
    token = cipher.decrypt(row["auth"]).decode()
    if action not in {"list", "status"}:
        raise CloudError("Ukendt handling.", 400)
    if action == "status":
        changed = db.execute("UPDATE bambu_cloud_sessions SET checked=? WHERE owner=? AND client=? AND checked<=?",
                             (now, *identity, now - 2)).rowcount
        db.commit()
        if not changed:
            raise CloudError("Vent et par sekunder, og prøv igen.", 429)
    printers = devices(token)
    if action == "list":
        return dict(printers=printers)
    serial = data.get("serial")
    printer = next((p for p in printers if p["serial"] == serial), None)
    if not printer or not printer["online"]:
        raise CloudError("Vælg en onlineprinter på din Bambu-konto.", 400)
    return dict(printer=printer, status=device_status(status_report(token, serial)))


def register(a):
    @a.app.post("/api/slice/cloud/<action>")
    @login_required
    def cloud(action):
        if not current_user.is_admin:
            return jsonify(ok=False, error="Ingen adgang."), 403
        if not cloud_origin():
            return jsonify(ok=False, error="Åbn Fjord3D via HTTPS for at bruge Bambu Cloud."), 403
        if not 1 <= (request.content_length or 0) <= 8192:
            return jsonify(ok=False, error="Ugyldige data."), 400
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(ok=False, error="Ugyldige data."), 400
        with closing(a.get_conn()) as db:
            try:
                return jsonify(ok=True, **_cloud(db, action, data))
            except (CloudError, InvalidToken) as exc:
                if isinstance(exc, InvalidToken) or exc.status == 401:
                    forget_session(db)
                    return jsonify(ok=False, error=EXPIRED), 401
                return jsonify(ok=False, error=str(exc)), exc.status
            except (OSError, KeyError, TypeError, ValueError, AttributeError):
                return jsonify(ok=False, error=UNAVAILABLE), 502
