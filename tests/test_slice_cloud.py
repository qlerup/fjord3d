"""Only synthetic accounts and a local transport stub. No provider traffic."""
from contextlib import closing
import io
import json
import sqlite3
from types import SimpleNamespace
import zipfile

from flask import Flask
from flask_login import LoginManager, UserMixin, login_user
import pytest

import bambu_cloud as cloud
import studio_bridge
from studio_service.calibrations import table
from studio_service.presets import classify_labels, is_preset_question


class User(UserMixin):
    def __init__(self, uid):
        self.id = int(uid)
        self.is_admin = self.id in (1, 2)


SERIAL = "TESTDEVICE012"
AUTH = "test-cloud-session-token"
HEAD = {"Origin": "http://localhost", "X-Fjord3D-Cloud": "1"}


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
        CREATE TABLE bambu_cloud_sessions (owner PRIMARY KEY, client, auth, expires, sent, attempts DEFAULT 0,
                                          checked DEFAULT 0);
        CREATE TABLE files (id INTEGER PRIMARY KEY, filename);
        CREATE TABLE slice_artifacts (file_id, sha256);
        CREATE TABLE bambu_calibrations (id INTEGER PRIMARY KEY, owner, printer, side, diameter,
            recorded, readings, UNIQUE (owner, printer, side, diameter));
        """)
    svc = SimpleNamespace(app=flask, get_conn=connect, file_disk_path=lambda r: tmp_path / "Test.3mf",
                          user_can_access_file=lambda user,row,perm: user.id==1 and perm=="upload",
                          calls=[], sent=[], task="job1")
    cloud.register(svc)
    studio_bridge.register(svc)

    def provider(path, *, token=None, body=None):
        svc.calls.append(path)
        if path.endswith("sendemail/code"):
            assert body == dict(email="test@example.com", type="codeLogin")
            return {}
        if path.endswith("/login"):
            if body != dict(account="test@example.com", code="123456"):
                raise cloud.CloudError("Afvist",400)
            return {"accessToken":AUTH, "refreshToken":"never-store"}
        assert token == AUTH and path.endswith("/bind")
        return {"devices":[dict(dev_id=SERIAL, dev_product_name="H2D", name="QA", online=True,
                                dev_access_code="hidden-lan-code", print_status="RUNNING"),
                           dict(dev_id="SECONDDEVICE001", dev_product_name="H3C", name="QA2", online=False)]}

    def status_report(token, serial):
        assert token==AUTH and serial==SERIAL
        svc.sent.append(serial)
        return dict(gcode_state="RUNNING", task_id=svc.task, mc_percent=15, subtask_name="Test",
                    ams={"ams":[{"id":"0","tray":[{"id":1,"tray_type":"PLA","k":"0.029"},
                                                   {"id":2,"tray_type":"ABS","k":0}]},
                                {"id":128,"tray":[{"id":0,"tray_type":"PETG","k":"nan"}]}]})

    monkeypatch.setattr(cloud,"_request",provider)
    monkeypatch.setattr(cloud,"status_report",status_report)
    return svc


def client(service, uid=1):
    c=service.app.test_client()
    if uid:
        with c.session_transaction() as s:
            s["_user_id"]=str(uid)
            s["_fresh"]=True
    return c


def call(c, action, **data):
    return c.post("/api/slice/cloud/"+action, json=data, headers=HEAD)


def login(service):
    c=client(service)
    assert call(c,"code",email="test@example.com").json["pending"]
    assert call(c,"login",code="123456").json["connected"]
    return c


def test_only_authenticated_same_origin_admin(service):
    for path in ("/api/slice/cloud/code", "/api/slice/studio/open"):
        assert client(service,0).post(path,json={},headers=HEAD).status_code==401
        assert client(service,3).post(path,json={},headers=HEAD).status_code==403
        assert client(service).post(path,json={}).status_code==403
        assert client(service).post(path,json={},headers={**HEAD,"Origin":"http://elsewhere.test"}).status_code==403
        assert client(service).post(path,json={},headers={**HEAD,"Sec-Fetch-Site":"cross-site"}).status_code==403
        for bad in ("http://[", "http://localhost/path", "http://localhost?other"):
            assert client(service).post(path,json={},headers={**HEAD,"Origin":bad}).status_code==403
        assert client(service).post(path,json={"email":"a"*8200},headers=HEAD).status_code==400
    assert not service.calls


def test_private_session_and_device_binding(service):
    c=login(service)
    assert not call(client(service),"session").json["connected"]
    assert call(client(service,2),"list").status_code==401
    result=call(c,"list")
    assert result.json["printers"][0]["serial"]==SERIAL
    assert b"hidden-lan-code" not in result.data and AUTH.encode() not in result.data
    with closing(service.get_conn()) as db:
        row=db.execute("SELECT * FROM bambu_cloud_sessions").fetchone()
        assert all(value not in row["auth"] for value in (AUTH.encode(),b"never-store",b"123456"))
    assert call(c,"status",serial="NOTBOUND").status_code==400
    assert call(c,"logout").status_code==200
    assert call(c,"list").status_code==401
    assert not service.sent


def test_email_rate_limit_and_code_attempts(service):
    c=client(service)
    assert call(c,"code",email="invalid").status_code==400
    assert call(c,"resume",email="test@example.com").json["pending"]
    assert not service.calls
    assert call(c,"code",email="test@example.com").status_code==429
    for _ in range(5):
        assert call(c,"login",code="000000").status_code==400
    assert call(c,"login",code="123456").status_code==400
    assert len(service.calls)==5
    assert not call(c,"session").json["connected"]


@pytest.mark.parametrize("action", ["calibration", "stop", "send", "command"])
def test_signed_commands_never_go_through_status_mqtt(service, action):
    c=login(service)
    r=call(c,action,serial=SERIAL,kind="history",diameter="0.4",confirmed=True)
    assert r.status_code==400
    assert not service.sent


def test_all_bound_printers_and_only_reported_tray_values(service):
    c=login(service)
    devices=call(c,"list").json["printers"]
    assert [(p["model"],p["online"]) for p in devices]==[("H2D",True),("H3C",False)]
    r=call(c,"status",serial=SERIAL,command="stop")
    assert r.status_code==200
    assert r.json["status"]["state"]=="RUNNING"
    assert [s.get("k") for s in r.json["status"]["slots"]]==[0.029,None,None]
    assert service.sent==[SERIAL]
    assert call(c,"status",serial=SERIAL).status_code==429


def test_print_preview_preserves_slice_and_omits_editable_geometry(service):
    path=service.file_disk_path(None)
    with zipfile.ZipFile(path,"w") as archive:
        archive.writestr("3D/3dmodel.model","<model><resources><object/></resources><build/></model>")
        archive.writestr("3D/Objects/object_1.model","geometry")
        archive.writestr("Metadata/model_settings.config",
                         "<config><object/><plate><metadata/><model_instance/></plate><assemble/></config>")
        archive.writestr("Metadata/plate_1.gcode",b"; test byte-for-byte")
        archive.writestr("Metadata/plate_1.gcode.md5",b"fixture")
        archive.writestr("Metadata/project_settings.config",b"{}")
    with closing(service.get_conn()) as db, path.open("rb") as f:
        db.execute("INSERT INTO files VALUES (1,'Test.gcode.3mf')")
        db.execute("INSERT INTO slice_artifacts VALUES (1,?)",(studio_bridge.digest(f),))
        db.commit()
    with service.app.test_request_context():
        login_user(User(2))
        with pytest.raises(ValueError):
            studio_bridge.prepare(service,1,io.BytesIO())
        login_user(User(1))
        output=io.BytesIO()
        studio_bridge.prepare(service,1,output)
        with zipfile.ZipFile(output) as out:
            assert "3D/Objects/object_1.model" not in out.namelist()
            assert b"<object" not in out.read("3D/3dmodel.model")
            assert b"model_instance" not in out.read("Metadata/model_settings.config")
            assert b"<plate>" in out.read("Metadata/model_settings.config")
            assert out.read("Metadata/plate_1.gcode")==b"; test byte-for-byte"
            assert out.read("Metadata/plate_1.gcode.md5")==b"fixture"
        path.write_bytes(b"changed")
        with pytest.raises(ValueError,match="ændret"):
            studio_bridge.prepare(service,1,io.BytesIO())


def test_empty_cloud_delivery_receipt_and_no_redirects(monkeypatch):
    def send(client, verb, url, **kw):
        assert verb=="POST" and url.startswith("https://api.bambulab.com/")
        assert kw["allow_redirects"] is False
        return SimpleNamespace(status_code=200,content=b"")
    monkeypatch.setattr(cloud.requests.Session,"request",send)
    assert cloud._request("user-service/user/sendemail/code",body={"type":"codeLogin"})=={}


@pytest.mark.parametrize("layout", ["order", "created", "reverse"])
def test_official_history_accepts_only_complete_label_rows(layout):
    head=["Name","Filament","Nozzle ID","Nozzle Flow","Factor K","Action"]
    labels=list(head)
    for n,k in [(1,"0.027"),(2,"0.050")]:
        fields=["A_"+str(n),"PETG",str(n),"Standard",k]
        if layout=="created":
            fields.insert(2,fields.pop())
        labels.extend(fields)
    if layout=="reverse":
        labels=labels[::-1]
    assert [(r["position"],r["value"]) for r in table(labels)]==[("1",0.027),("2",0.05)]
    assert table(labels[:-1])==[]
    assert table(["Name","Filament","Factor K","Action","Blue","PETG","0,038"])[0]["value"]==.038
    for bad in ("nan","0.1","1.100","-0.01",""):
        assert table(head+["Blue","PLA","1","Standard",bad])==[]
    assert not table(["Account","Password","0.027"]) and not table([])


def test_table_confirmation_is_exact_and_isolated_per_user_and_nozzle(service,monkeypatch):
    current={"results":[{"name":"Sample","value":.025,"flow":"Standard","filament":"Test","position":""}],
             "side":"left", "diameter":"0.4"}
    owners=set()
    def fake_send(action,owner,view="",payload=b"",length=0,plate="-"):
        owners.add(owner)
        if action=="calibrations":
            return json.dumps(current).encode()
        assert action in {"open","probe","close"}
        return b""
    monkeypatch.setattr(studio_bridge,"_send",fake_send)
    c=client(service)
    other=client(service,2)
    def studio(c,action,**kw):
        return c.post("/api/slice/studio/"+action,json=kw,headers=HEAD)
    assert studio(c,"calibrations").status_code==410
    view=studio(c,"open").json["view"]
    assert studio(c,"calibrations",view="bad").status_code==400
    table1=studio(c,"calibrations",view=view)
    assert table1.headers["Cache-Control"]=="no-store" and table1.status_code==200
    data=dict(view=view,printer="Example",diameter="0.4",side="left",fingerprint=table1.json["fingerprint"])
    assert studio(c,"record",**data).status_code==200
    current["side"]="right"
    current["results"][0]["value"]=.035
    assert studio(c,"record",**data).status_code==409
    data.update(side="right",fingerprint=studio(c,"calibrations",view=view).json["fingerprint"])
    assert studio(c,"record",**data).status_code==200
    assert studio(c,"close",view=view).status_code==200 and len(owners)==1
    assert studio(c,"record",**data).status_code==410
    assert studio(other,"history").json["groups"]==[]
    groups=studio(c,"history").json["groups"]
    assert {g["side"]:g["results"][0]["value"] for g in groups}=={"left":.025,"right":.035}
    assert studio(other,"forget",id=groups[0]["id"]).json["groups"]==[]
    assert len(studio(c,"history").json["groups"])==2
    assert len(studio(c,"forget",id=groups[0]["id"]).json["groups"])==1


def test_only_the_complete_studio_preset_question_is_accepted():
    question = ("Do you want to synchronize your personal data from Bambu Cloud? \n"
                "It contains the following information:\n1. Process presets\n2. Filament presets")
    assert is_preset_question(question)
    assert is_preset_question(question + "\n3. Printer presets")
    assert is_preset_question(question.replace("personal data", "personal\n data"))
    assert not is_preset_question(question + "\n4. Delete presets")
    assert not is_preset_question(question.replace("from", "to"))
    assert not is_preset_question("Synchronization")
    assert not is_preset_question("Send print job")
    assert classify_labels([]) == "missing"
    assert classify_labels(["Yes", "No"]) == "missing"
    assert classify_labels(["Synchronization", *question.splitlines(), "Yes", "No"]) == "match"
    assert classify_labels([question.replace("personal", "per\u200bsonal")]) == "match"
    assert classify_labels([question, "Delete local settings"]) == "different"


def test_studio_profile_progress_is_scoped_to_the_session(service, monkeypatch):
    state = {"status": "profiles"}

    def send(action, owner, view="", payload=b"", length=0, plate="-"):
        if action in ("probe", "open"):
            return b""
        assert view and owner and not payload
        return json.dumps(state).encode()

    monkeypatch.setattr(studio_bridge, "_send", send)
    c = client(service)
    url = "/api/slice/studio/"
    assert c.post(url + "profiles", json={}, headers=HEAD).status_code == 410
    view = c.post(url + "open", json={}, headers=HEAD).json["view"]
    assert c.post(url + "profiles", json={"view": "other"}, headers=HEAD).status_code == 400
    for action in ("connect", "printers", "profiles", "print"):
        response = c.post(url + action, json={"view": view}, headers=HEAD)
        assert response.json == {"ok": True, "status": "profiles"}
    assert c.post(url + "record", json={"view": view}, headers=HEAD).status_code == 422
    state["status"] = "ready"
    assert c.post(url + "profiles", json={"view": view}, headers=HEAD).json["status"] == "ready"
    state.clear()
    state["error"] = "profiles"
    failed = c.post(url + "profiles", json={"view": view}, headers=HEAD)
    assert failed.status_code == 422 and "spørgsmål om profiler" in failed.json["error"]


def test_native_sync_checks_input_and_rechecks_source_before_save(service, monkeypatch):
    snapshot = {
        "printer": "Unit 2", "side": "right", "diameter": "0.4",
        "results": [dict(name="right_STD_PLA", value=.032, flow="Standard", filament="PLA", position="")],
    }
    received = []

    def send(action, owner, view="", payload=b"", length=0, plate="-"):
        if action in ("probe", "open", "close"):
            return b""
        assert action in ("sync", "calibrations")
        if action == "sync":
            received.append(json.loads(payload))
            assert length == len(payload)
        return json.dumps(snapshot).encode()

    monkeypatch.setattr(studio_bridge, "_send", send)
    c = client(service)

    def invoke(action, **kwargs):
        return c.post("/api/slice/studio/"+action, json=kwargs, headers=HEAD)

    assert not invoke("session").json["active"]
    view = invoke("open").json["view"]
    assert invoke("sync", view=view, printer="Unit 2", side="other").status_code == 400
    assert invoke("sync", view=view, printer="a"*97, side="").status_code == 400
    assert not received
    get = invoke("sync", view=view, printer="Unit 2", side="right", ignored="other")
    assert received == [dict(side="right", printer="Unit 2")]
    assert get.status_code == 200 and get.json["results"] == snapshot["results"]
    assert invoke("history").json["groups"] == []
    target = dict(view=view, side="right", printer="Unit 2", diameter="0.4", fingerprint=get.json["fingerprint"])
    for change in (dict(printer="Unit 1"), dict(diameter="0.6"), dict(side="left")):
        assert invoke("record", **{**target, **change}).status_code == 400
    assert invoke("history").json["groups"] == []
    assert invoke("record", **target).status_code == 200
    snapshot["results"][0]["value"] = .033
    assert invoke("record", **target).status_code == 409
    assert invoke("history").json["groups"][0]["results"][0]["value"] == .032
    snapshot.clear()
    snapshot["error"] = "select"
    assert invoke("sync", view=view, printer="Unit 1", side="right").status_code == 422
    assert invoke("close", view=view).status_code == 200
    assert not invoke("session").json["active"]


def test_mqtt_transport_can_only_request_status(monkeypatch):
    report={"gcode_state":"IDLE",**{str(i):"field" for i in range(10)}}
    published=[]
    class Transport:
        def tls_set_context(self,context):
            assert context.check_hostname
        def username_pw_set(self,username,password):
            assert username=="u_123" and password==AUTH
        def connect(self,host,port,**kw):
            assert host=="us.mqtt.bambulab.com" and port==8883
            self.on_connect(self,None,None,SimpleNamespace(is_failure=False),None)
        def subscribe(self,topic,qos):
            assert topic=="device/"+SERIAL+"/report"
            self.on_subscribe(self,None,0,[SimpleNamespace(is_failure=False)],None)
        def publish(self,topic,payload,qos):
            assert topic=="device/"+SERIAL+"/request"
            published.append(json.loads(payload))
        def loop(self,timeout):
            self.on_message(self,None,SimpleNamespace(topic="device/"+SERIAL+"/report",retain=False,
                payload=json.dumps({"print":dict(report,command="push_status")}).encode()))
            return cloud.mqtt.MQTT_ERR_SUCCESS
        def disconnect(self):
            pass
    monkeypatch.setattr(cloud,"_request",lambda *a,**kw:{"uid":123})
    monkeypatch.setattr(cloud.mqtt,"Client",lambda *a,**kw:Transport())
    assert cloud.status_report(AUTH,SERIAL)["gcode_state"]=="IDLE"
    assert len(published)==1 and set(published[0])=={"pushing"}
    assert published[0]["pushing"]["command"]=="pushall"
