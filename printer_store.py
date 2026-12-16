"""Per-account LAN secrets, single-use approvals and immutable K snapshots."""
import base64
import hashlib
import hmac
import json
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

from bambu_report import MODELS, verify_model


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS lan_connections (
            owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            serial TEXT NOT NULL, config BLOB NOT NULL, notify INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(owner, serial)
        );
        CREATE TABLE IF NOT EXISTS lan_tickets (
            owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            serial TEXT NOT NULL, action TEXT NOT NULL, token TEXT NOT NULL,
            expires INTEGER NOT NULL, payload BLOB NOT NULL,
            PRIMARY KEY(owner, token)
        );
        CREATE INDEX IF NOT EXISTS lan_expiry ON lan_tickets(expires);
        CREATE TABLE IF NOT EXISTS lan_dispatch (
            serial TEXT PRIMARY KEY, lease TEXT NOT NULL, expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lan_readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            serial TEXT NOT NULL, name TEXT NOT NULL, model TEXT NOT NULL,
            recorded INTEGER NOT NULL, readings TEXT NOT NULL, fingerprint TEXT NOT NULL,
            version TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS lan_readings_owner ON lan_readings(owner, serial, id);
        CREATE TABLE IF NOT EXISTS lan_transfers (
            owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token TEXT NOT NULL, expires INTEGER NOT NULL, sent INTEGER NOT NULL, total INTEGER NOT NULL,
            PRIMARY KEY(owner, token)
        );
        CREATE TABLE IF NOT EXISTS lan_job_preview (
            owner INTEGER NOT NULL, serial TEXT NOT NULL, archive TEXT NOT NULL,
            file_id INTEGER NOT NULL REFERENCES slice_artifacts(file_id) ON DELETE CASCADE,
            digest TEXT NOT NULL,
            PRIMARY KEY(owner, serial),
            FOREIGN KEY(owner,serial) REFERENCES lan_connections(owner,serial) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS slice_nozzle_reports (
            file_id INTEGER PRIMARY KEY REFERENCES slice_artifacts(file_id) ON DELETE CASCADE,
            report TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lan_slice_assignments (
            file_id INTEGER PRIMARY KEY REFERENCES slice_artifacts(file_id) ON DELETE CASCADE,
            owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            serial TEXT NOT NULL, choices TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lan_project_spools (
            file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            stamp TEXT NOT NULL, owner INTEGER NOT NULL, serial TEXT NOT NULL,
            plate INTEGER NOT NULL, filament INTEGER NOT NULL, profile TEXT NOT NULL, color TEXT NOT NULL,
            address TEXT NOT NULL, position INTEGER NOT NULL,
            PRIMARY KEY(file_id,plate,filament),
            FOREIGN KEY(owner,serial) REFERENCES lan_connections(owner,serial) ON DELETE CASCADE
        );
    """)


def migrate(db):
    # Old pairings were global and carried no owner ID. They can be adopted
    # without sharing a credential only when a single administrator exists.
    if not db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('lan_ownership_v2','1')").rowcount:
        return
    legacy = db.execute("SELECT serial,model,config FROM lan_printers").fetchall()
    admins = db.execute("SELECT id FROM users WHERE lower(role)='admin'").fetchall()
    if legacy and len(admins) == 1:
        owner = admins[0][0]
        old = Fernet(base64.urlsafe_b64encode(
            hashlib.sha256(("Fjord3D LAN " + str(current_app.secret_key)).encode()).digest()))
        for serial, model, blob in legacy:
            if model not in MODELS:
                continue
            try:
                entry = json.loads(old.decrypt(blob))
                if entry["serial"] != serial or entry["model"] != model:
                    continue
                entry["name"] = model
            except (InvalidToken, KeyError, TypeError, ValueError):
                continue
            db.execute("INSERT OR IGNORE INTO lan_connections(owner,serial,config) VALUES(?,?,?)",
                       (owner, serial, seal(owner, entry)))
            db.execute("DELETE FROM lan_printers WHERE serial=?", (serial,))


def _cipher(owner):
    key = hmac.digest(str(current_app.secret_key).encode(), f"Fjord3D LAN v2 {owner}".encode(), "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


def seal(owner, data):
    return _cipher(owner).encrypt(json.dumps(data, ensure_ascii=False, allow_nan=False).encode())


def public(config, notify=False):
    return dict(serial=config["serial"], name=config["name"], model=config["model"],
                camera="322" in config["pins"], transfer="990" in config["pins"], notify=bool(notify))


def connections(db, owner):
    entries = []
    for row in db.execute(
            "SELECT c.*, r.version, r.fingerprint FROM lan_connections c LEFT JOIN lan_readings r "
            "ON r.id=(SELECT id FROM lan_readings WHERE owner=c.owner AND serial=c.serial ORDER BY id DESC LIMIT 1) "
            "WHERE c.owner=? ORDER BY c.serial", (owner,)):
        try:
            info = public(json.loads(_cipher(owner).decrypt(row["config"])), row["notify"])
            if row["version"]:
                info.update(saved_version=row["version"], saved_fingerprint=row["fingerprint"])
            entries.append(info)
        except InvalidToken:
            entries.append(dict(serial=row["serial"], name="Kræver ny parring", model="", unavailable=True))
    return entries


def connection(db, owner, serial):
    row = db.execute("SELECT config FROM lan_connections WHERE owner=? AND serial=?", (owner, serial)).fetchone()
    if not row:
        raise ValueError("Vælg en tilsluttet printer.")
    config = json.loads(_cipher(owner).decrypt(row[0]))
    if config["serial"] != serial:
        raise ValueError("Forbindelsen skal oprettes igen.")
    verify_model(serial, config["model"])
    return config


def issue(db, owner, serial, action, payload, seconds=300):
    now = int(time.time())
    token = secrets.token_urlsafe(24)
    db.execute("DELETE FROM lan_tickets WHERE expires<=?", (now,))
    db.execute("DELETE FROM lan_transfers WHERE expires<=?", (now,))
    if action in ("pair", "plan"):
        db.execute("DELETE FROM lan_tickets WHERE owner=? AND serial=? AND action=?", (owner, serial, action))
    db.execute("INSERT INTO lan_tickets VALUES(?,?,?,?,?,?)",
               (owner, serial, action, token, now + seconds, seal(owner, payload)))
    db.commit()
    return token


def status_token(owner, config, snapshot):
    # Polling a dashboard should not cause a DB write for every refresh.
    return seal(owner, [secrets.token_urlsafe(16), fingerprint(config), snapshot]).decode("ascii")


def consume_status(db, owner, config, token):
    try:
        nonce, digest, snapshot = json.loads(_cipher(owner).decrypt(str(token).encode(), ttl=75))
        if digest != fingerprint(config):
            raise InvalidToken()
    except (InvalidToken, ValueError):
        raise ValueError("Godkendelsen er udløbet. Hent status igen.") from None
    now = int(time.time())
    db.execute("DELETE FROM lan_tickets WHERE expires<=?", (now,))
    if not db.execute("INSERT OR IGNORE INTO lan_tickets VALUES(?,?,?,?,?,?)",
                      (owner, config["serial"], "spent", nonce, now + 90, b"")).rowcount:
        raise ValueError("Godkendelsen er allerede brugt. Hent status igen.")
    db.commit()
    return snapshot


def claim(db, owner, serial, action, token):
    row = db.execute("DELETE FROM lan_tickets WHERE owner=? AND serial=? AND action=? AND token=? "
                     "AND expires>? RETURNING payload", (owner, serial, action, str(token), int(time.time()))).fetchone()
    if not row:
        raise ValueError("Godkendelsen er udløbet eller allerede brugt. Hent status igen.")
    return json.loads(_cipher(owner).decrypt(row[0]))


def pair(db, owner, serial, token, name=""):
    config = claim(db, owner, serial, "pair", token)
    if name:
        config["name"] = name
    db.execute("INSERT INTO lan_connections(owner,serial,config) VALUES(?,?,?) ON CONFLICT(owner,serial) "
               "DO UPDATE SET config=excluded.config", (owner, serial, seal(owner, config)))
    db.execute("DELETE FROM lan_tickets WHERE owner=? AND serial=?", (owner, serial))
    db.commit()
    return public(config)


def fingerprint(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, allow_nan=False).encode()).hexdigest()


def save_table(db, owner, config, rows, expected, version):
    digest = fingerprint(rows)
    if not rows or expected != digest:
        raise ValueError("Tabellen er tom eller ændret. Hent og gennemgå værdierne igen.")
    db.execute("INSERT INTO lan_readings(owner,serial,name,model,recorded,readings,fingerprint,version) VALUES(?,?,?,?,?,?,?,?)",
               (owner, config["serial"], config["name"], config["model"], int(time.time()),
                json.dumps(rows, ensure_ascii=False, allow_nan=False), digest, version or ""))
    db.commit()


def history(db, owner):
    # Never attach a legacy display name to a serial by guessing.
    groups = [dict(id=r["id"], printer=r["name"], serial=r["serial"], model=r["model"], recorded=r["recorded"],
                   results=json.loads(r["readings"]), fingerprint=r["fingerprint"], legacy=False)
              for r in db.execute("SELECT * FROM lan_readings WHERE owner=? ORDER BY id DESC", (owner,))]
    groups.extend(dict(id=r["id"], printer=r["printer"], side=r["side"], diameter=r["diameter"],
                       recorded=r["recorded"], results=json.loads(r["readings"]), legacy=True)
                  for r in db.execute("SELECT * FROM bambu_calibrations WHERE owner=? ORDER BY recorded DESC,id DESC",
                                      (owner,)))
    return groups
