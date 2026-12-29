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
import printer_discovery as discovery
import printer_filaments as spools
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
        CREATE TABLE slice_artifacts (file_id INTEGER PRIMARY KEY, sha256);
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
    for route in ("test", "camera", "status", "control", "print", "calibrations", "filaments"):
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


def test_art_uses_only_bundled_printer_models(service, monkeypatch, tmp_path):
    root = tmp_path / "resources"
    monkeypatch.setattr(report, "PRINTERS", root / "printers")
    cover = root / "profiles" / "BBL" / (report.H3C + "_cover.png")
    tool = root / "web/device_page_html/assets/rack_hotend_job_preview.png"
    for path in (cover, tool):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"synthetic png")
    route = PREFIX + "art/"
    c = client(service)
    for name in (report.H3C, "hotend"):
        url = route + name + ".png"
        assert client(service, 0).get(url).status_code == 401
        assert client(service, 3).get(url).status_code == 403
        response = c.get(url)
        assert response.status_code == 200 and response.mimetype == "image/png"
        assert response.cache_control.private and response.data == b"synthetic png"
    preview = root / "images" / "printer_thumbnail_N10_png.png"
    preview.parent.mkdir()
    preview.write_bytes(b"larger image")
    response = c.get(route + report.H3C + ".png")
    assert response.data == b"larger image" and response.cache_control.private
    preview.unlink()
    preview.symlink_to(tool)
    assert c.get(route + report.H3C + ".png").data == b"synthetic png"
    (cover.parent / "Test_cover.png").write_bytes(b"custom file")
    assert c.get(route + "Test.png").status_code == 404
    assert c.get(route + report.H2C + ".png").status_code == 404
    cover.unlink()
    cover.symlink_to(tool)
    assert c.get(route + report.H3C + ".png").status_code == 404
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
    for model in (report.H2D, report.H3C):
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
        head = next(t for t in tools if t["physical"] == 0)
        assert (head["temperature"], head["target"]) == (215, 230)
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


@pytest.mark.parametrize("model", (report.H2D, report.H3C))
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


def test_preview_is_bound_to_owner_printer_archive_and_slice(service, monkeypatch):
    c, other = client(service), client(service, 2)
    pair(c)
    pair(c, serial=OTHER)
    pair(other)
    artifact(service, report.H2D)
    with closing(service.get_conn()) as db:
        db.execute("ALTER TABLE files ADD COLUMN thumb_rel TEXT DEFAULT 'test.png'")
        db.commit()
    plan = call(c, "plan", file_id=1)
    assert call(c, "print", file_id=1, md5=plan["plate"]["md5"], token=plan["token"],
                bed=plan["plate"]["bed"], empty=True, confirmed=True, choices=plan["choices"])["accepted"]
    command = next(cmd for cmd in service.calls if cmd and cmd["command"] == "project_file")
    job = dict(gcode_file=command["url"], subtask_name="Test", gcode_state="RUNNING")
    monkeypatch.setattr(lan, "exchange", lambda cfg: report.status(job, cfg["model"]))
    service._thumb_url_for_row = lambda row, endpoint, file_id: "/api/files/1/thumb"

    def preview(user=c, serial=SERIAL):
        status = call(user, "status", serial)["status"]
        assert "archive" not in status
        return status["thumbnail"]

    assert not preview()  # Current file access is checked again.
    service.user_can_access_file = lambda user, row, perm: perm == "view"
    assert preview() == "/api/files/1/thumb"
    assert not preview(other) and not preview(c, OTHER)
    for state, path in (("IDLE", command["url"]), ("RUNNING", "Test.3mf"),
                        ("FINISH", "fjord-0123456789abcdef.gcode.3mf")):
        job.update(gcode_state=state, gcode_file=path)
        assert not preview()
    job.update(gcode_file=command["url"])
    assert preview()
    with closing(service.get_conn()) as db:
        db.execute("UPDATE slice_artifacts SET sha256='new version'")
        db.commit()
    assert not preview()
    assert call(c, "forget", confirmed=True)["ok"]
    with closing(service.get_conn()) as db:
        assert not db.execute("SELECT * FROM lan_job_preview").fetchone()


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
    status = report.status(data, report.H3C)
    assert status["slots"][0]["tray"] == tray
    unit = status["units"][0]
    assert unit["kind"] == kind
    assert [i for i, value in enumerate(unit["presence"]) if value] == [slot]
    assert None not in unit["presence"]


def test_dashboard_distinguishes_empty_unknown_and_unidentified():
    ams = dict(ams=[dict(id=0, info="3", tray=[dict(id=1, tray_type="PLA")]),
                    dict(id=129, info="4"), dict(id=33, info="7")])
    r = report.status(dict(ams=ams), report.P3C)
    assert [u["presence"] for u in r["units"]] == [[None, True, None, None], [None]*7, [None]]
    ams["tray_exist_bits"] = f"{(1 << 43) | (1 << 17) | 6:x}"
    r = report.status(dict(ams=ams), report.P3C)
    assert [u["presence"] for u in r["units"]] == [
        [False, True, True, False], [False]*6 + [True], [True]]
    # Present but unidentified spools must not become selectable print routes.
    assert [(s["unit"], s["slot"]) for s in r["slots"]] == [(0, 1)]


def test_dashboard_measured_and_target_temperatures():
    r = report.status(dict(bed_temp=(60 << 16) | 54, device=dict(
        ctc=dict(info=dict(temp=(45 << 16) | 32)),
        nozzle=dict(info=[dict(id=0, temp=(215 << 16) | 210), dict(id=1, temp=27)]))), report.H2D)
    assert (r["bed"], r["bed_target"], r["chamber"], r["chamber_target"]) == (54, 60, 32, 45)
    assert [(t["temperature"], t["target"]) for t in r["nozzles"]] == [(210, 215), (27, 0)]
    r = report.status(dict(bed_temper=45.4, bed_target_temper=55, ctt=0, chamber_temper=28,
                           nozzle_temper=201, nozzle_target_temper=209, nozzle_diameter="0.4"), "Bambu Lab A1")
    assert (r["bed"], r["bed_target"], r["chamber"], r["chamber_target"]) == (45.4, 55, 28, 0)
    assert (r["nozzles"][0]["temperature"], r["nozzles"][0]["target"]) == (201, 209)
    empty = report.status(dict(bed_temp=0xffffffff, ctt=1000))
    for name in ("bed", "chamber", "nozzle"):
        assert empty[name] is None and empty[name+"_target"] is None


def test_dashboard_external_spool_follows_real_nozzle():
    data = simulated(report.H2D)
    data["vir_slot"] = [dict(id=254, tray_type="TPU"), dict(id=255, tray_type="PLA")]
    r = report.status(data, report.H2D)
    spools.describe_routes(report.H2D, r)
    assert [s["tool"] for s in r["external"]] == ["Venstre", "Højre"]
    data = simulated(report.H3C)
    data["vir_slot"] = [dict(id=255, tray_type="TPU")]
    r = report.status(data, report.H3C)
    spools.describe_routes(report.H3C, r)
    assert not r["external"][0].get("tool")  # The first nozzle is feeding from AMS.
    r["nozzles"][0]["loaded"] = None
    spools.describe_routes(report.H3C, r)
    assert r["external"][0]["tool"] == "Hotend 1"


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


@pytest.mark.parametrize("model", report.MODELS)
def test_inventory_uses_physical_feed_and_model(model):
    serial, alias, *_ = report.DEVICES[model]
    serial += "TESTABCD"
    report.verify_model(serial, model)
    tray = dict(id=1, tray_type="PLA", tray_info_idx="GFA00", tray_color="02aa55ff", remain=23)
    uid = 0
    data = dict(printer_model=alias)
    if model in report.DIRECT:
        uid = 32
        # The mounted tool is not in its rack but keeps its own address.
        data.update(device=dict(nozzle=dict(info=[
            dict(id=0, addr_id=3, type="HS00-0.4", snow=(uid << 8)+1, bind_ams=[uid])])))
        pos, kind, side = 19, "6", ""
    elif model in report.DUAL:
        data.update(device=dict(nozzle=dict(info=[dict(id=1, type="HS00-0.4", bind_ams=[0]),
                                                  dict(id=0, type="HS00-0.4", bind_ams=[1])])))
        pos, kind, side = 1, "101", "left"
    else:
        data.update(nozzle_diameter="0.4", vt_tray=dict(tray, id=255))
        pos, kind, side = 0, "1", ""
    data.update(ams=dict(ams=[dict(id=uid, info=kind, tray=[tray])]))
    printer = dict(serial=serial, model=model)
    live = report.status(data, model)
    inventory = spools.inventory(printer, live)
    first = inventory["spools"][0]
    assert first["key"] == f"{uid}/1" and first["color"] == "#02AA55"
    assert first["remaining"] == 23 and first["code"] == "GFA00"
    path, = first["paths"]
    assert path["position"] == pos and path["side"] == side
    if model not in (*report.DUAL, *report.DIRECT):
        assert inventory["spools"][1]["key"] == "255/0"
    choice = dict(key=first["key"], position=pos)
    submitted = dict(revision=inventory["revision"], serial=serial, choices=[choice])
    row = dict(material="PLA", color="#02aa55", diameter="0.4", flow="standard", side=side, slot=4)
    tray["remain"] = 20
    approved = spools.verify_match(printer, report.status(data, model), submitted, [row], model)
    assert approved[0]["tool"]["position"] == pos
    with pytest.raises(ValueError):
        spools.verify_match(printer, live, dict(submitted, choices=[choice, choice]), [row, row], model)
    for wrong in (dict(material="ABS"), dict(color="#010203"), dict(diameter="0.6"), dict(side="right")):
        with pytest.raises(ValueError):
            spools.verify_match(printer, live, submitted, [{**row, **wrong}], model)
    tray["tray_color"] = "FEFEFEFF"
    with pytest.raises(spools.Changed):
        spools.verify_match(printer, report.status(data, model), submitted, [row], model)


def test_h2c_physical_nozzles_also_follow_the_ams():
    raw = simulated(report.H2C)
    raw["device"]["nozzle"]["info"] = [
        dict(id=1, type="HS00-0.4", bind_ams=[0]),
        dict(id=17, type="HS00-0.4", bind_ams=[1], snow=0x100),
        dict(id=19, type="HS00-0.4", bind_ams=[1], snow=0x101)]
    raw["ams"]["ams"].append(dict(id=1, info="1", tray=[
        dict(id=i, tray_type="PLA", tray_color="123456FF") for i in [0, 1, 2]]))
    live = report.status(raw, report.H2C)
    printer = dict(serial=SERIAL, model=report.H2C)
    stock = spools.inventory(printer, live)
    assert [[t["position"] for t in s["paths"]] for s in stock["spools"]] == [[1], [17], [19], [17, 19]]
    choices = [dict(key="1/1", position=19), dict(key="0/1", position=1), dict(key="1/0", position=17)]
    submitted = dict(serial=SERIAL, revision=stock["revision"], choices=choices)
    right = dict(material="PLA", color="#123456", diameter="0.4", flow="standard", side="right", extruder=2)
    rows = [dict(right, hotend=19), dict(right, hotend=1, extruder=1, side="left", color="#010203"),
            dict(right, hotend=17)]
    matched = spools.verify_match(printer, live, submitted, rows, report.H2C)
    tools = [m["tool"]["position"] for m in matched]
    assert tools == [19, 1, 17]
    plate = dict(model=report.H2C, preferred=tools, materials=[dict(r, flow="Standard") for r in rows])
    lan.check_hardware(plate, live)
    assert plate["nozzle_mapping"] == [19, 1, 17]
    rows[0]["hotend"] = 17
    with pytest.raises(ValueError):
        spools.verify_match(printer, live, submitted, rows, report.H2C)
    raw["device"]["nozzle"]["info"][1]["snow"] = 0x101
    conflict = spools.inventory(printer, report.status(raw, report.H2C))
    assert conflict["spools"][2]["paths"] == [] and conflict["revision"] != stock["revision"]


def test_pre_slice_refresh_and_persisted_choices_are_private(service):
    c = client(service)
    pair(c)
    assert not call(client(service, 2), "filaments")["ok"]
    assert not call(client(service, 3), "filaments")["ok"]
    inventory = call(c, "filaments")
    assert inventory["ok"] and inventory["spools"][0]["key"] == "0/1"
    before = len(service.calls)
    submitted = dict(serial=SERIAL, revision=inventory["revision"], choices=[dict(key="0/1", position=1)])
    row = dict(material="PLA", color="#010203", diameter="0.4", flow="standard", side="left")
    with closing(service.get_conn()) as db, service.app.test_request_context(method="POST", json={}, headers=HEAD):
        assignment = api.check_assignment(db, 1, submitted, [row], report.H2D)
        assert len(service.calls) == before + 1 and service.calls[-1] is None
        with pytest.raises(spools.Changed):
            api.check_assignment(db, 1, dict(submitted, revision="stale"), [row], report.H2D)
        db.execute("INSERT INTO slice_artifacts VALUES(7,'abc')")
        spools.save(db, 7, assignment)
        db.commit()
        assert spools.saved_choices(db, 7, 2, DETAILS) is None
        assert spools.saved_choices(db, 7, 1, dict(DETAILS, serial=OTHER)) is None
        saved = spools.saved_choices(db, 7, 1, DETAILS)
        assert saved == assignment["choices"]
        live = report.status(simulated(report.H2D), report.H2D)
        plate = dict(materials=[dict(compatible=[[0, 1]])])
        found = spools.restore(saved, DETAILS, live, plate, [None])
        assert found["matched"] and not found["changed"] and found["choices"] == [[0, 1]]
        live["slots"][0]["color"] = "#000000"
        stale = spools.restore(saved, DETAILS, live, plate, [[0, 1]])
        assert stale["changed"] and stale["choices"] == [None]
    assert call(c, "forget", confirmed=True)["ok"]
    with closing(service.get_conn()) as db:
        assert spools.saved_choices(db, 7, 1, DETAILS) is None


def test_project_slot_preferences_are_private_and_follow_the_pairing(service):
    c = client(service)
    pair(c)
    file = dict(id=19, uploaded_at="stamp")
    plain = dict(profile="PLA", color="#aabbcc")
    hint = dict(profile="PLA", color="#AABBCC", position=1, key="1/2", serial=SERIAL)
    plate = dict(rows=[dict(plain, source=hint), dict(plain, source=dict(hint, serial=OTHER))])
    with closing(service.get_conn()) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("INSERT INTO files VALUES(19,'project.3mf')")
        spools.save_project_spools(db, file, 1, [plate])
        assert db.execute("SELECT count(*) FROM lan_project_spools").fetchone()[0] == 1
        for owner, stamp in ((1,"stamp"), (2,"stamp"), (1,"replacement")):
            restored = [dict(rows=[plain.copy(), plain.copy()])]
            spools.load_project_spools(db, dict(file,uploaded_at=stamp), owner, restored)
            assert restored[0]["rows"][0].get("source") == (hint if owner == 1 and stamp == "stamp" else None)
            assert "source" not in restored[0]["rows"][1]
        db.execute("DELETE FROM lan_connections WHERE owner=1 AND serial=?", (SERIAL,))
        assert not db.execute("SELECT 1 FROM lan_project_spools").fetchone()


def test_automatic_printer_identity(service, monkeypatch):
    c = client(service)
    serial = "094TEST123"
    details = dict(serial=serial, host=DETAILS["host"])
    pins = call(c, "probe", **details)["pins"]
    tested = call(c, "test", **details, verified=True, pins=pins, code="localTest")
    assert tested["name"] == tested["model"] == report.H2D
    paired = call(c, "pair", serial=serial, confirmed=True, token=tested["token"], name=" Gyngehesten ")
    assert paired["printer"]["name"] == "Gyngehesten"
    edited = call(c, "test", serial=serial, editing=True, verified=True, pins=pins)
    assert edited["name"] == "Gyngehesten"
    payload = dict(gcode_state="IDLE", printer_model="O1D", dev_name="Printer 1", subtask_name="Testjob")
    monkeypatch.setattr(lan, "exchange", lambda config, command=None: report.status(payload, config["model"]))
    args = dict(host=DETAILS["host"], pins=pins, verified=True, code="localTest")
    live = call(c, "test", **args)
    assert live["model"] == report.H2D and live["name"] == "Printer 1"
    payload["printer_model"] = "N10"
    conflict = call(c, "test", serial=serial, editing=True, **args)
    assert not conflict["checks"]["status"] and "token" not in conflict
    payload.clear()
    payload.update(gcode_state="IDLE", subtask_name="Testjob")
    unknown = call(c, "test", **args)
    assert unknown["needs_model"] and "token" not in unknown
    assert call(c, "test", model=report.H3C, **args)["name"] == report.H3C


def test_bambu_discovery_packets():
    packet = b"NOTIFY * HTTP/1.1\r\nNT: urn:bambulab-com:device:3dprinter:1\r\nUSN: 094abc123\r\n"
    host = DETAILS["host"]
    expected = dict(host=host, serial="094ABC123")
    assert discovery._announcement(packet + b"Location: http://example.org", host) == expected
    reply = packet.replace(b"NOTIFY * HTTP/1.1", b"HTTP/1.1 200 OK").replace(b"NT:", b"st:")
    assert discovery._announcement(reply, host) == expected
    assert not discovery._announcement(packet, "203.0.113.1")
    assert not discovery._announcement(packet + b"usn: OTHER1234", host)
    assert not discovery._announcement(packet.replace(b"3dprinter", b"camera"), host)
    assert not discovery._announcement(packet + b"x"*8192, host)


def test_discovery_access(service, monkeypatch):
    monkeypatch.setattr(lan, "discover", lambda: [dict(host=DETAILS["host"], serial="094ABC123")])
    url = PREFIX + "discover"
    c = client(service)
    assert client(service, 3).post(url, json={}, headers=HEAD).status_code == 403
    assert c.post(url, json={}).status_code == 403
    assert c.get(url).status_code == 405
    response = c.post(url, json={}, headers=HEAD)
    assert "no-store" in response.headers["Cache-Control"]
    assert response.json == dict(ok=True, printers=[dict(host=DETAILS["host"], serial="094ABC123", model=report.H2D)])
    assert not service.calls


@pytest.mark.skipif(not hasattr(discovery.socket, "AF_UNIX"), reason="Linux Docker socket")
def test_discovery_helper(monkeypatch, tmp_path):
    import threading

    path = str(tmp_path / "search.sock")
    monkeypatch.setenv("FJORD3D_DISCOVERY_SOCKET", path)
    with pytest.raises(ValueError, match="printer-discovery"):
        discovery.discover()

    def reply():
        for host in (DETAILS["host"], "127.0.0.1"):
            conn, _ = server.accept()
            with conn:
                conn.sendall(json.dumps([dict(host=host, serial=SERIAL, extra="ignored")]).encode())

    with discovery.socket.socket(discovery.socket.AF_UNIX, discovery.socket.SOCK_STREAM) as server:
        server.settimeout(3)
        server.bind(path)
        server.listen(1)
        worker = threading.Thread(target=reply)
        worker.start()
        assert discovery.discover() == [dict(host=DETAILS["host"], serial=SERIAL)]
        with pytest.raises(ValueError, match="printer-discovery"):
            discovery.discover()
        worker.join(4)


def test_camera_retry_and_certificate_review(service, monkeypatch):
    c = client(service)
    real_frames = api.camera.frames

    def rejected(*args):
        raise api.camera.CameraError("Kameraet afviste login.")

    monkeypatch.setattr(api.camera, "frames", rejected)
    first = pairing(c)
    assert first["checks"]["camera_issue"] == "Kameraet afviste login."
    assert first["checks"]["camera"] is False
    monkeypatch.setattr(api.camera, "frames", real_frames)
    second = pairing(c)
    assert second["checks"]["camera"] is True and "camera_issue" not in second["checks"]
    assert not call(c, "pair", token=first["token"], confirmed=True)["ok"]
    service.pins["322"] = "d"*64
    changed = call(c, "test", **DETAILS, verified=True, pins=PINS, code="localTest")
    assert changed["checks"]["camera"] is False and changed["checks"]["camera_reverify"]
    assert pairing(c)["checks"]["camera"] is True


def test_h2d_usb_required_before_approval_and_upload(service, monkeypatch):
    c = client(service)
    pair(c, model=report.H2D)
    artifact(service, report.H2D)
    state = simulated(report.H2D, "IDLE")
    def read_only(config):
        return report.status(state, config["model"])
    monkeypatch.setattr(lan, "exchange", read_only)
    state["sdcard"] = False
    assert "USB" in call(c, "plan", file_id=1)["error"]
    state["sdcard"] = True
    plan = call(c, "plan", file_id=1)
    data = dict(file_id=1, md5=plan["plate"]["md5"], token=plan["token"], bed=plan["plate"]["bed"],
                empty=True, confirmed=True, choices=plan["choices"])
    state["sdcard"] = False
    assert "USB" in call(c, "print", **data)["error"]
    assert not service.uploads
    del state["sdcard"]
    data["token"] = call(c, "plan", file_id=1)["token"]
    def interrupted(*args):
        raise ConnectionResetError()
    monkeypatch.setattr(lan, "upload", interrupted)
    assert "Ingen startkommando" in call(c, "print", **data)["error"]
