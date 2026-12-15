"""Synthetic admin accounts, jobs, tools and K readings. No network access."""
import base64
from contextlib import closing
from copy import deepcopy
import hashlib
import io
import json
import sqlite3
from types import SimpleNamespace
import zipfile

from cryptography.fernet import Fernet
from flask import Flask
from flask_login import LoginManager, UserMixin
import pytest

import bambu_lan as lan
import bambu_report as report
import printer_api as api
import printer_store as store

SERIAL = "TESTDEVICE012"
OTHER = "TESTDEVICE013"
HEAD = {"Origin": "http://localhost", "X-Fjord3D-LAN": "1"}
PINS = {"8883": "a"*64, "990": "b"*64, "322": "c"*64}
DETAILS = dict(name="Værksted", model=report.H2D, host="192.168.10.249", serial=SERIAL)
PREFIX = "/api/slice/lan/"


class User(UserMixin):
    def __init__(self, uid):
        self.id = int(uid)
        self.is_admin = self.id in (1, 2)


def simulated(model, state="IDLE"):
    rack = model == report.H3C
    tools = ([dict(id=0, addr_id=3, type="HH00-0.6", snow=(32 << 8)+7, bind_ams=[32]),
              dict(id=16, addr_id=0, type="HS00-0.4", snow=(32 << 8)+8, bind_ams=[32])] if rack else
             [dict(id=0, type="HH00-0.6", bind_ams=[1]), dict(id=1, type="HS00-0.4", bind_ams=[0])])
    return dict(gcode_state=state, mc_percent=15, mc_remaining_time=130, subtask_name="Test", task_id=91,
                layer_num=15, total_layer_num=100, cali_version=7, printer_model=model,
                lights_report=[dict(node="chamber_light", mode="off")], hms=[],
                ams=dict(ams=[dict(id="32" if rack else "0", info="6" if rack else "101",
                                   humidity_raw="27", tray=[dict(id=8 if rack else 1, tray_type="PLA",
                                   tray_info_idx="TEST", tray_color="010203FF", k="0.023")])]),
                device=dict(extruder=dict(info=[dict(id=0, temp=(230 << 16) | 215), dict(id=1, temp=43)]),
                            nozzle=dict(info=tools), bed=dict(info=dict(temp=55)), ctc=dict(info=dict(temp=35))))


@pytest.fixture
def service(tmp_path, monkeypatch):
    flask = Flask(__name__)
    flask.config.update(TESTING=True, SECRET_KEY="synthetic test key")
    LoginManager(flask).user_loader(User)

    def connect():
        db = sqlite3.connect(tmp_path / "test.sqlite")
        db.row_factory = sqlite3.Row
        return db

    with closing(connect()) as db:
        db.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, role);
        INSERT INTO users VALUES (1,'admin'), (2,'admin'), (3,'user');
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE lan_printers (serial TEXT PRIMARY KEY, model, config);
        CREATE TABLE files (id INTEGER PRIMARY KEY, filename);
        CREATE TABLE slice_artifacts (file_id, sha256);
        CREATE TABLE bambu_calibrations (id INTEGER PRIMARY KEY, owner, printer, side, diameter,
            recorded, readings, UNIQUE (owner, printer, side, diameter));
        INSERT INTO bambu_calibrations VALUES (1,1,'Værksted','left','0.4',1,'[{"value":0.012}]');
        """)
        store.init(db)
    svc = SimpleNamespace(app=flask, get_conn=connect, file_disk_path=lambda r: tmp_path / "Test.3mf",
                          user_can_access_file=lambda user,row,perm: user.id == 1 and perm == "upload",
                          calls=[], pins=PINS.copy(), camera=True, uploads=[], state="IDLE", task=1,
                          table=[dict(name="Mat", filament_id="GFA01", nozzle_id="HS00-0.4",
                                      extruder_id=1, cali_idx=1, k_value="0.025")])
    api.register(svc)

    def exchange(config, command=None):
        svc.calls.append(command)
        if config["code"] != "localTest":
            raise lan.LoginError("Printeren afviste LAN-login.")
        if command is None:
            if not svc.state:
                raise TimeoutError()
            return report.status({**simulated(config["model"], svc.state), "task_id": svc.task}, config["model"])
        if command["command"] == "extrusion_cali_get":
            assert command["filament_id"] == ""
            if svc.table is None:
                raise lan.Refused("Afvist")
            return dict(result="SUCCESS", filaments=svc.table)
        if svc.state == "PREPARE":
            raise lan.Uncertain("Ukendt svar.")
        return dict(accepted=True)

    def upload(config, stream, name, progress):
        stream.seek(0)
        svc.uploads.append(stream.read())
        progress(stream.tell())

    def frames(config, seconds=48):
        if svc.camera:
            yield b"synthetic"

    monkeypatch.setattr(lan, "connect", lambda *a: pytest.fail("No network"))
    monkeypatch.setattr(lan, "certificates", lambda host: dict(svc.pins))
    monkeypatch.setattr(lan, "exchange", exchange)
    monkeypatch.setattr(lan, "upload", upload)
    monkeypatch.setattr(api.camera, "frames", frames)
    return svc


def client(service, uid=1):
    c = service.app.test_client()
    if uid:
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
            s["_fresh"] = True
    return c


def call(c, endpoint, serial=SERIAL, **data):
    response = c.post(PREFIX+endpoint, json=dict(serial=serial, **data), headers=HEAD)
    assert b"localTest" not in response.data and DETAILS["host"].encode() not in response.data
    assert "no-store" in response.headers["Cache-Control"]
    return response.json


def pairing(c, **changes):
    details = {**DETAILS, **changes}
    pins = call(c, "probe", **details)["pins"]
    return call(c, "test", **details, verified=True, pins=pins, code="localTest")


def pair(c, **changes):
    tested = pairing(c, **changes)
    data = call(c, "pair", serial=changes.get("serial", SERIAL), token=tested["token"], confirmed=True)
    assert data["ok"]
    return data["printer"]


def test_only_authenticated_same_origin_admin(service):
    for route in ("test", "camera", "status", "control", "print", "calibrations"):
        path = PREFIX + route
        assert client(service, 0).post(path, json={}, headers=HEAD).status_code == 401
        assert client(service, 3).post(path, json={}, headers=HEAD).status_code == 403
        assert client(service).post(path, json={}).status_code == 403
        for bad in ("http://[", "http://localhost/path", "http://localhost?other", "https://other.invalid"):
            assert client(service).post(path, json={}, headers={**HEAD, "Origin": bad}).status_code == 403
        assert client(service).post(path, json={}, headers={**HEAD, "Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client(service).get(path).status_code == 405
    assert client(service).post("/api/slice/cloud/code").status_code == 404
    assert client(service).post("/api/slice/studio/open").status_code == 404
    assert client(service, 3).get(PREFIX+"list").status_code == 403
    assert not service.calls


def test_wizard_discard_expiry_login_and_certificate_change(service):
    c = client(service)
    for host in ("127.0.0.1", "printer.local", "http://192.168.0.2", "8.8.8.8", "169.254.1.1", "192.168.1.1:8000"):
        assert not call(c, "probe", **{**DETAILS, "host": host})["ok"]
    assert not call(c, "test", **DETAILS, pins=PINS, code="localTest")["ok"]
    assert not service.calls
    wrong = call(c, "test", **DETAILS, verified=True, pins=PINS, code="wrongcode")
    assert wrong["checks"]["auth"] is False and "token" not in wrong
    service.camera = False
    result = pairing(c)
    assert not result["checks"]["camera"] and result["checks"]["status"]
    assert not call(c, "pair", token=result["token"])["ok"]
    assert call(c, "discard", token=result["token"])["ok"]
    assert not call(c, "pair", token=result["token"], confirmed=True)["ok"]
    pending = pairing(c)
    with closing(service.get_conn()) as db:
        db.execute("UPDATE lan_tickets SET expires=0")
        db.commit()
    assert not call(c, "pair", token=pending["token"], confirmed=True)["ok"]
    assert c.get(PREFIX+"list").json["printers"] == []
    pair(c)
    assert not call(c, "retest")["checks"]["camera"]
    change = {**DETAILS, "editing": True, "name": "Ny", "host": ""}
    assert call(c, "test", **change, verified=True, pins=PINS, code="")["token"]
    service.pins["8883"] = "e"*64
    assert call(c, "probe", **change)["changed"]
    assert "certifikat" in call(c, "test", **change, verified=True, pins=PINS, code="localTest")["error"]
    assert not call(c, "test", **change, verified=True, pins=service.pins, code="")["ok"]
    assert all(not cmd or cmd["command"] == "extrusion_cali_get" for cmd in service.calls)


def test_restart_isolation_and_camera(service):
    c, other = client(service), client(service, 2)
    a = pair(c)
    b = pair(c, serial=OTHER, model=report.H3C)
    assert call(c, "notify", enabled=True)["ok"]
    with closing(service.get_conn()) as db:
        store.init(db)
        for row in db.execute("SELECT config FROM lan_connections"):
            assert b"localTest" not in row[0] and b"192.168." not in row[0]
    assert client(service).get(PREFIX+"list").json["printers"] == [{**a, "notify": True}, b]
    assert other.get(PREFIX+"list").json["printers"] == []
    for endpoint in ("status", "plan", "save", "camera", "retest", "control"):
        assert not call(other, endpoint)["ok"]
    assert c.post(PREFIX+"camera", json=dict(serial=SERIAL), headers=HEAD).data == b"\0\0\0\x09synthetic"
    assert not call(c, "forget")["ok"]
    assert call(c, "forget", confirmed=True)["ok"]
    assert not call(c, "status")["ok"]
    service.state = ""
    assert not call(c, "status", OTHER)["ok"]
    assert c.get(PREFIX+"list").json["printers"] == [b]


def test_both_heads_and_nonsequential_hotends():
    for model in report.MODELS:
        s = report.status(simulated(model), model)
        assert s["bed"] == 55 and s["chamber"] == 35 and s["minutes"] == 130
        assert s["units"][0]["humidity"] == 27 and s["slots"][0]["color"] == "#010203"
        assert s["cali_version"] == "7"
        tools = s["nozzles"]
        if model == report.H2D:
            assert [t["label"] for t in tools] == ["Højre", "Venstre"]
            assert s["slots"][0]["extruder"] == 1
        else:
            assert [t["position"] for t in tools] == [16, 19] and tools[1]["loaded"] == [32, 7]
            assert s["slots"][0]["position"] == 16
            assert s["slots"][0]["tray"] == 36
        assert next(t for t in tools if t["physical"] == 0)["temperature"] == 215
        raw = dict(filaments=[dict(nozzle_pos=0, nozzle_id="HH00-0.6", k_value=0.024),
                              dict(extruder_id=1, nozzle_id="HS00-0.4", k_value=0)])
        entries = report.calibration_table(raw, model, tools)
        assert {k["position"] for k in entries} == ({"Højre","Venstre"} if model == report.H2D else {"Hotend 4",""})
        assert {k["flow"] for k in entries} == {"High Flow","Standard"}
        for bad in ({}, dict(result="failed", filaments=[]), dict(filaments=[]), dict(filaments=[dict(k_value="nan")])):
            with pytest.raises(ValueError):
                report.calibration_table(bad, model, tools)
        assert report.calibration_table(dict(result="success", filaments=[]), model, tools) == []


def test_readings_approval_refusal_active_and_independent_snapshots(service):
    c = client(service)
    pair(c)
    pair(c, serial=OTHER)
    def history():
        return c.get(PREFIX+"history").json["groups"]
    assert history()[0]["legacy"]
    got = call(c, "calibrations")
    assert got["source"] == "table" and got["rows"][0]["position"] == "Venstre"
    assert not call(c, "save", fingerprint=got["fingerprint"])["ok"]
    service.table[0]["k_value"] = 0.028
    assert not call(c, "save", fingerprint=got["fingerprint"], confirmed=True)["ok"]
    for serial in (SERIAL, OTHER, SERIAL):
        got = call(c, "calibrations", serial)
        assert call(c, "save", serial, fingerprint=got["fingerprint"], confirmed=True)["ok"]
        service.table[0]["k_value"] += 0.001
    assert [g.get("serial") for g in history()] == [SERIAL, OTHER, SERIAL, None]
    assert history()[0]["results"] != history()[2]["results"]
    restored = client(service).get(PREFIX+"list").json["printers"]
    first = next(p for p in restored if p["serial"] == SERIAL)
    assert first["saved_version"] == "7" and first["saved_fingerprint"] == got["fingerprint"]
    service.table = None
    denied = call(c, "calibrations")
    assert denied["source"] == "active" and denied["active"][0]["k"] == 0.023 and "rows" not in denied
    assert denied["active"][0]["tool"] == "Venstre" and denied["active"][0]["diameter"] == "0.4"
    assert not call(c, "save", confirmed=True, fingerprint=got["fingerprint"])["ok"]
    other = client(service, 2)
    assert call(other, "delete-history", id=1, confirmed=True)["ok"]
    assert len(history()) == 4 and other.get(PREFIX+"history").json["groups"] == []
    assert call(c, "delete-history", id=1, confirmed=True)["ok"]
    assert len(history()) == 3


def test_bound_controls_never_retry(service):
    c = client(service)
    service.state = "RUNNING"
    pair(c)
    def act(action, **changes):
        return call(c, "control", action=action, token=call(c, "status")["token"], **changes)
    token = call(c, "status")["token"]
    service.task = 2
    assert not call(c, "control", token=token, action="stop", confirmed=True)["ok"]
    assert not act("stop")["ok"] and not act("project_file")["ok"]
    assert act("pause")["accepted"]
    assert act("light-on")["accepted"]
    service.state = "PAUSE"
    assert act("resume")["accepted"]
    service.state = "PREPARE"
    token = call(c, "status")["token"]
    assert call(c, "control", action="stop", token=token, confirmed=True)["uncertain"]
    assert not call(c, "control", action="stop", token=token, confirmed=True)["ok"]
    assert [cmd["command"] for cmd in service.calls if cmd] == [
        "extrusion_cali_get", "pause", "ledctrl", "resume", "stop"]


def artifact(service, model):
    path = service.file_disk_path(None)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Metadata/project_settings.config", json.dumps(dict(
            printer_model=model, curr_bed_type="Textured PEI Plate", filament_colour=["#010203"])))
        archive.writestr("Metadata/slice_info.config", """<config><plate>
            <nozzle id="0" extruder_id="1" />
            <filament id="1" group_id="0" type="PLA" color="#010203" tray_info_idx="TEST" nozzle_diameter="0.4" />
        </plate></config>""")
        archive.writestr("Metadata/plate_1.gcode", "G1 X1 Y2 E1")
    with closing(service.get_conn()) as db:
        db.execute("INSERT INTO files VALUES (1,'Test.3mf')")
        db.execute("INSERT INTO slice_artifacts VALUES (1,?)", (hashlib.sha256(path.read_bytes()).hexdigest(),))
        db.commit()
    return path


@pytest.mark.parametrize("model", report.MODELS)
def test_one_shot_print_permissions_integrity_and_progress(service, model):
    c, other = client(service), client(service, 2)
    pair(c, model=model)
    pair(other, model=model)
    path = artifact(service, model)
    assert not call(other, "plan", file_id=1)["ok"]
    plan = call(c, "plan", file_id=1)
    assert plan["choices"] == ([[0, 1]] if model == report.H2D else [[32, 8]])
    assert not call(other, "print", file_id=1, token=plan["token"])["ok"]
    data = dict(file_id=1, md5=plan["plate"]["md5"], token=plan["token"], bed=plan["plate"]["bed"],
                empty=True, confirmed=True, choices=plan["choices"])
    for bad in (dict(confirmed=False), dict(empty=False), dict(md5=""), dict(bed="other")):
        assert not call(c, "print", **{**data, **bad})["ok"]
    service.state = "RUNNING"
    assert not call(c, "print", **data)["ok"]
    assert not service.uploads
    service.state = "IDLE"
    data["token"] = call(c, "plan", file_id=1)["token"]
    assert call(c, "print", **data)["accepted"]
    assert call(c, "progress", token=data["token"])["sent"] == path.stat().st_size
    assert not call(c, "print", **data)["ok"]
    assert len(service.uploads) == 1 and service.uploads[0] == path.read_bytes()
    path.write_bytes(b"changed")
    assert not call(c, "plan", file_id=1)["ok"]


def test_tool_changes_and_wrong_material_fail_closed():
    r = report.status(simulated(report.H2D), report.H2D)
    plate = dict(model=report.H2D, bed="Smooth", materials=[
        dict(material="PLA", diameter="0.4", extruder=1, flow="Standard", code="TEST", color="#010203")])
    lan.check_hardware(plate, r)
    assert lan.mapping(plate, r["slots"]) == [[0, 1]]
    for change in (dict(extruder=0), dict(material="PETG"), dict(unit=4)):
        with pytest.raises(ValueError):
            lan.mapping(plate, [{**r["slots"][0], **change}], [[0, 1]])
    for change in (dict(bed_type="Textured"), dict(nozzles=[])):
        with pytest.raises(ValueError):
            lan.check_hardware(plate, {**r, **change})
    for change in (dict(diameter="0.8"), dict(flow="High Flow")):
        other = deepcopy(plate)
        other["materials"][0].update(change)
        with pytest.raises(ValueError):
            lan.check_hardware(other, r)


@pytest.mark.parametrize("single", [True, False])
def test_migrate_only_unambiguous_existing_pairings(service, single):
    cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(
        ("Fjord3D LAN "+service.app.secret_key).encode()).digest()))
    blob = cipher.encrypt(json.dumps({**DETAILS, "code": "localTest", "pins": PINS}).encode())
    with service.app.app_context(), closing(service.get_conn()) as db:
        db.execute("INSERT INTO lan_printers VALUES(?,?,?)", (SERIAL, report.H2D, blob))
        if single:
            db.execute("DELETE FROM users WHERE id=2")
        store.migrate(db)
        db.execute("DELETE FROM users WHERE id=2")
        store.migrate(db)
        assert len(store.connections(db, 1)) == int(single)
        assert not store.connections(db, 2)


@pytest.mark.parametrize("unit,kind,slot,bit,tray", [
    (2, 1, 3, 11, 11), (0, 3, 0, 0, 0), (129, 4, 0, 17, 129),
    (16, 5, 2, 26, 26), (32, 6, 8, 36, 36), (33, 7, 5, 42, 42),
])
def test_presence_overrides_stale_tray_details(unit, kind, slot, bit, tray):
    data = dict(ams=dict(ams=[dict(id=str(unit), info=str(kind), tray=[
        dict(id=slot, tray_color="010203FF", tray_type="PLA")])], tray_exist_bits="0"))
    assert not report.status(data, report.H3C)["slots"]
    data["ams"]["tray_exist_bits"] = f"{1 << bit:x}"
    assert report.status(data, report.H3C)["slots"][0]["tray"] == tray


def test_dynamic_h3c_mapping_uses_real_tools_before_and_after_upload(monkeypatch):
    cfg = {"model": report.H3C}
    state = report.status(simulated(report.H3C), report.H3C)
    commands, replies, uploads = [], [[16], [16], [0]], []
    plate = dict(model=report.H3C, dynamic=True, md5="abc", materials=[dict(
        material="PLA", diameter="0.4", group=0, extruder=1, flow="Standard", code="TEST", color="#010203")])

    def exchange(printer, command=None):
        if not command:
            return state
        commands.append(command)
        assert command == dict(command="get_auto_nozzle_mapping", version=1,
                               group_info=[dict(id=0, ext=1, dia=.4, vol="Standard")])
        return dict(version=1, mapping=replies.pop(0))

    monkeypatch.setattr(lan, "exchange", exchange)
    monkeypatch.setattr(lan, "upload", lambda *args: uploads.append(args[2]))
    lan.resolve_groups(cfg, plate)
    lan.check_hardware(plate, state)
    assert plate["materials"][0]["tool"] == "Hotend 1"
    with pytest.raises(ValueError, match="ændret dysefordelingen"):
        lan.send(cfg, io.BytesIO(), plate, [[32, 8]], state["slots"])
    assert len(uploads) == 1 and len(commands) == 3 and not replies
    for invalid in ([], [-1], ["16"], [None], [64]):
        replies.append(invalid)
        with pytest.raises(ValueError, match="hotends"):
            lan.resolve_groups(cfg, plate)


def test_h3c_never_reassigns_an_explicitly_loaded_hotend_by_slot_number():
    data = simulated(report.H3C)
    data["ams"]["ams"][0]["tray"].append(dict(id=0, tray_type="PLA"))
    slots = report.status(data, report.H3C)["slots"]
    assert slots[0]["position"] is None and slots[1]["position"] == 16

def test_device_lease_is_shared_between_workers_but_not_between_printers(service):
    c1, c2 = client(service), client(service, 2)
    pair(c1)
    pair(c2)
    pair(c2, serial=OTHER)
    service.state = "RUNNING"
    token = call(c2, "status")["token"]
    with closing(service.get_conn()) as db, api.dispatching(db, SERIAL):
        assert not call(c1, "forget", confirmed=True)["ok"]
        assert not call(c2, "control", action="pause", token=token)["ok"]
        assert call(c2, "control", OTHER, action="pause", token=call(c2, "status", OTHER)["token"])["accepted"]
        assert call(c1, "status")["ok"]
    assert call(c2, "control", action="pause", token=token)["accepted"]
    with closing(service.get_conn()) as db:
        db.execute("INSERT INTO lan_dispatch VALUES(?,?,0)", (SERIAL, "expired"))
        db.commit()
    assert call(c1, "forget", confirmed=True)["ok"]


def test_status_diagnostics_distinguish_missing_contact_login_and_report(service, monkeypatch):
    c = client(service)
    pair(c)
    for problem, expected in ((TimeoutError(), [False, None, None]),
                              (lan.LoginError("Afvist"), [True, False, None]),
                              (lan.MissingStatus("Mangler"), [True, True, False])):
        def failed(config):
            raise problem
        monkeypatch.setattr(lan, "exchange", failed)
        res = call(c, "retest")
        assert [res["checks"][k] for k in ("contact", "auth", "status")] == expected
        assert "token" not in res


def test_bounded_request_data(service):
    c = client(service)
    payload = b'{"value":"' + b'x'*16384 + b'"}'
    for overrides in ({}, {"CONTENT_LENGTH": "", "wsgi.input_terminated": True}):
        assert c.post(PREFIX+"test", data=payload, content_type="application/json", headers=HEAD,
                      environ_overrides=overrides).status_code == 413
    assert not service.calls

@pytest.mark.parametrize("model,ext,position,uid", [
    (report.H2D, 1, 1, 254), (report.H2D, 2, 0, 255), (report.H3C, 1, 19, 252)
])
def test_external_holder_follows_real_extruder(monkeypatch, model, ext, position, uid):
    sample = simulated(model)
    if model == report.H3C:
        sample["device"]["nozzle"]["info"][0].pop("snow")
    raw = dict(id=uid, tray_type="PLA", tray_color="010203FF")
    sample["vir_slot"] = [raw]
    status = report.status(sample, model)
    selected = next(t for t in status["nozzles"] if t["position"] == position)
    plate = dict(model=model, md5="abc", materials=[None, dict(
        material="PLA", diameter=selected["diameter"], extruder=ext, flow=selected["flow"])])
    lan.check_hardware(plate, status)
    assert plate["external"]["id"] == uid
    messages = []
    def broker(printer, command=None):
        if command:
            messages.append(command)
            return {"accepted": True}
        return status
    monkeypatch.setattr(lan, "exchange", broker)
    monkeypatch.setattr(lan, "upload", lambda *a: None)
    lan.send({"model": model}, io.BytesIO(), plate, None)
    assert len(messages) == 1
    assert messages[0]["use_ams"] is False
    assert messages[0]["ams_mapping"] == [-1, uid if uid < 254 else -1]
    assert messages[0]["ams_mapping2"] == [dict(ams_id=255, slot_id=255), dict(ams_id=uid, slot_id=0)]
    status["external"][0]["material"] = "ABS"
    with pytest.raises(ValueError, match="eksterne spole"):
        lan.send({"model": model}, io.BytesIO(), plate, None)
    assert len(messages) == 1

def test_model_registry_and_live_device_must_agree(service, tmp_path, monkeypatch):
    (tmp_path / "device.json").write_text(json.dumps({"00.00.00.00": {
        "sn_prefix": "QA1", "printer_type": "MOCK", "display_name": "Bambu Lab Other"}}))
    monkeypatch.setattr(report, "PRINTERS", tmp_path)
    report.studio_models.cache_clear()
    try:
        c = client(service)
        for prefix, wrong in (("094", report.H3C), ("32X", report.H2D), ("QA1", report.H2D)):
            failure = call(c, "probe", **{**DETAILS, "serial": prefix+"TEST123", "model": wrong})
            assert not failure["ok"] and "printermodel" in failure["error"]
        assert not service.calls
        report.verify_model("32XTEST123", report.H3C)
        report.verify_model("094TEST123", report.H2D)
        report.status({"printer_model": "N10"}, report.H3C)
        for code in ("N10", "H3C", "MOCK"):
            with pytest.raises(ValueError, match="printermodel"):
                report.status({"printer_model": code}, report.H2D)
    finally:
        report.studio_models.cache_clear()


def test_filament_names_only_decorate_unambiguous_ids(service, tmp_path, monkeypatch):
    root = tmp_path / "resources"
    profiles = root / "profiles" / "BBL" / "filament"
    profiles.mkdir(parents=True)
    monkeypatch.setattr(report, "PRINTERS", root / "printers")
    for code, name in (("TEST1", "PLA"), ("TEST2", "ABS"), ("TEST2", "ASA")):
        (profiles / (name+" @base.json")).write_text(json.dumps({
            "type": "filament", "filament_id": code, "name": name + " @base"}))
    report.stock_names.cache_clear()
    try:
        assert client(service).get(PREFIX+"history").json["filaments"] == {"TEST1": "PLA"}
    finally:
        report.stock_names.cache_clear()
