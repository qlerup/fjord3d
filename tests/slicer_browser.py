"""Run with Playwright and a local Docker image. Uses an ephemeral test database."""
import os
import secrets
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import sync_playwright, expect


SERVER = """
import os, secrets, trimesh
for key in ('DATA_DIR','UPLOAD_ROOT','TUS_TMP_DIR','THUMBS_DIR'):
    os.environ[key] = '/tmp/qa/' + key
import app, bambu_lan
import bambu_report, bambu_camera, time, io
from PIL import Image
def block_network(*args):
    raise AssertionError("Printer network disabled")
bambu_lan.connect = block_network
bambu_lan.discover = lambda: []
bambu_lan.certificates = lambda host: {"8883":"a"*64, "990":"b"*64, "322":"c"*64}
lamps = {}
def simulate(p, command=None):
    if p["code"] != "12345678":
        raise bambu_lan.LoginError("Printeren afviste LAN-login.")
    if command:
        if command["command"]=="extrusion_cali_get":
            return dict(result="SUCCESS",filaments=[
                dict(nozzle_pos=i, extruder_id=i, nozzle_id="HS00-0.4", filament_id="GFA00",
                     k_value=0.021+i*0.003, name="Profil "+str(i)) for i in [0,1]])
        if command["command"]=="get_auto_nozzle_mapping":
            return dict(mapping=[16,17],version=1)
        if command["command"]=="project_file":
            assert command["ams_mapping"] == [28,29]
        elif command["command"]=="ledctrl":
            lamps[p["serial"]] = command["led_mode"]
        else:
            assert command["command"] in ("pause","resume","stop")
        return dict(accepted=True)
    rack = p["serial"] in ("RACKTEST", "READYTEST", "AREATEST")
    reported = "H3C" if rack else "H2D"
    tools = [dict(id=i+(16 if rack else 0), type="HH00-0.6" if i and rack else "HS00-0.4",
                  snow=(32 << 8)+i if rack else i<<8, temp=205+i, bind_ams=[32 if rack else i]) for i in [0,1]]
    def tray(n, color):
        return dict(id=n,tray_type="PLA",tray_info_idx="GFA00",tray_color=color+"FF",remain=74)
    units = ([dict(id=32,humidity_raw=28,info="6",tray=[tray(0,"000000"),tray(1,"000000")])] if rack else [
        dict(id=0,humidity_raw=28,info="1",tray=[tray(0,"1177AA"),tray(1,"FFFFFF")]),
        dict(id=1,humidity_raw=26,info="101",tray=[tray(0,"EE5522")])])
    data = dict(printer_model=reported, gcode_state="IDLE" if p["serial"]=="READYTEST" else "RUNNING",
                print_error=0,mc_percent=32,subtask_name="Testjob",layer_num=5,total_layer_num=9,
                bed_temp=(60 << 16) | 56, chamber_temper=31, ctt=0, mc_remaining_time=76,
                lights_report=[dict(node="chamber_light",mode=lamps.get(p["serial"],"off"))],cali_version=1,
                device=dict(nozzle=dict(info=tools)),
                ams=dict(ams=units, tray_exist_bits="30000000" if rack else "13"))
    if p["serial"] == "AREATEST":
        data["device"]["nozzle"]["info"] = [
            dict(id=16+i, type="HS00-"+size, snow=(32 << 8)+i, bind_ams=[32])
            for i,size in enumerate(("0.2","0.2","0.8"))]
        data["ams"]["tray_exist_bits"] = "70000000"
        units[0]["tray"] = [tray(0,"008833"), tray(1,"F12010"), tray(2,"000000")]
    return bambu_report.status(data,p["model"])
def frames(p, seconds=48):
    if p["serial"]=="READYTEST":
        return
    image=io.BytesIO()
    Image.new("RGB",(96,54),"#c64014").save(image,format="JPEG")
    for i in range(3):
        yield image.getvalue()
        time.sleep(0.05)
bambu_camera.frames=frames
bambu_lan.exchange=simulate
bambu_lan.upload=lambda p,stream,name,progress: progress(stream.seek(0,2))
app._ensure_storage_dirs()
app.init_db()
uid = app.create_user('materials', secrets.token_hex(18), 'admin')
user = app.load_user(str(uid))
folder = app.ensure_user_storage_ready(user)
source = app.folder_abs_path(folder)[1] / 'Test.stl'
trimesh.creation.box(extents=[24,18,8]).export(source)
row = app.upsert_file_record(folder, source.name, source, "uploader", None)
app._process_thumbnail_for_file_id(row["id"])
import json, zipfile, slice_geometry
project = source.with_name("Two plates.3mf")
slice_geometry.painted_project(trimesh.creation.box(extents=[16,12,4]), {}, 1, project)
with zipfile.ZipFile(project) as z:
    model = z.read("3D/3dmodel.model").decode()
model = model.replace("</build>", '<item objectid="1" transform="2 0 0 0 1 0 0 0 1 100 0 0"/></build>')
with zipfile.ZipFile(project, "w") as z:
    z.writestr("3D/3dmodel.model", model)
    z.writestr("Metadata/model_settings.config", "<config>" + "".join(
        f'<plate><model_instance><metadata key="object_id" value="1"/>'
        f'<metadata key="instance_id" value="{i}"/></model_instance></plate>' for i in [0,1]) + "</config>")
    z.writestr("Metadata/project_settings.config", json.dumps(dict(
        printer_settings_id="Bambu Lab H3C 0.4 nozzle", print_settings_id="0.20mm Standard @BBL H3C",
        filament_settings_id=["Bambu PLA Basic @BBL H3C", "Bambu PLA Basic @BBL H3C 0.6 nozzle"],
        filament_diameter_map=["0.4","0.6"], filament_volume_map=["0","1"],
        filament_colour=["#118822","#ff7711"], wall_filament="1", sparse_infill_filament="2",
        solid_infill_filament="2", support_filament="1", support_interface_filament="1")))
app.upsert_file_record(folder, project.name, project, user.username, None)

parts = source.with_name("Tre plader.3mf")
slice_geometry.painted_project(trimesh.creation.box(extents=[42,30,10]), {}, 1, parts)
with zipfile.ZipFile(parts) as z:
    model = z.read("3D/3dmodel.model").decode()
model = model.split("</object>")[0] + '</object><object id="2" type="model"><components>' + "".join(
    f'<component objectid="1" transform="1 0 0 0 1 0 0 0 1 {x} 0 0"/>' for x in [-35,35]
) + '</components></object></resources><build>' + '<item objectid="2"/>'*3 + '</build></model>'
with zipfile.ZipFile(parts,"w") as z:
    z.writestr("3D/3dmodel.model",model)
    z.writestr("Metadata/model_settings.config", '<config><object id="2"><metadata key="name" value="Vinger"/></object>' + "".join(
        f'<plate><model_instance><metadata key="object_id" value="2"/>'
        f'<metadata key="instance_id" value="{i}"/></model_instance></plate>' for i in [0,1,2]) + "</config>")
app.upsert_file_record(folder, parts.name, parts, user.username, None)

ring = source.with_name("Ring.stl")
trimesh.creation.annulus(r_min=6,r_max=23,height=9,sections=96).export(ring)
app.upsert_file_record(folder, ring.name, ring, user.username, None)

invalid = source.with_name("Test med hul.stl")
broken = trimesh.creation.box(extents=[24,18,8])
broken.update_faces([i for i in range(len(broken.faces)) if i != 1])
broken.export(invalid)
app.upsert_file_record(folder, invalid.name, invalid, user.username, None)

# This test server never contacts Bambu Cloud. Keep the actual Flask routes,
# account isolation, 3MF validation, file store and Studio-backed slicer.
import makerworld_client as mw
class FakeMakerWorld:
    def open(self, req, timeout):
        url = req.full_url
        if url == mw.LOGIN:
            data = json.loads(req.data)
            body = {"accessToken":"browser-demo"} if data.get("code")=="012345" else {"loginType":"verifyCode"}
        elif url == mw.API + "/design-service/design/123?trafficSource=browse&visitHistory=false":
            body = dict(id=123,title="Testklods",license="CC-BY",instances=[dict(id=11,title="Kladde")])
        elif url == mw.API + "/design-service/design/123/instances":
            body = dict(hits=[dict(id=22,title="Fin profil")])
        elif url == mw.API + "/design-service/instance/22/f3mf?type=download":
            assert req.get_header("Authorization") == "Bearer browser-demo"
            body = dict(url="https://makerworld.bblmw.com/qa.3mf")
        elif url == "https://makerworld.bblmw.com/qa.3mf":
            assert not req.get_header("Authorization")
            sample = source.parent.parent / "browser-model.3mf"
            slice_geometry.painted_project(trimesh.creation.box(extents=[16,12,4]), {}, 1, sample)
            # Two instances of the same mesh on a single MakerWorld plate.
            with zipfile.ZipFile(sample) as z:
                entries={name:z.read(name) for name in z.namelist()}
            entries["3D/3dmodel.model"]=entries["3D/3dmodel.model"].replace(
                b'</build>',b'<item objectid="1" transform="1 0 0 0 1 0 0 0 1 30 0 0"/></build>')
            with zipfile.ZipFile(sample,"w") as z:
                for name,content in entries.items():
                    z.writestr(name,content)
            body = sample.read_bytes()
        else:
            raise AssertionError("Unexpected provider endpoint")
        result = io.BytesIO(body if isinstance(body,bytes) else json.dumps(body).encode())
        result.status, result.headers = 200, {}
        return result
mw._transport = lambda cookies: FakeMakerWorld()

@app.app.get('/' + os.environ.pop('QA_LOGIN'))
def qa_login():
    app.login_user(user)
    return app.redirect('/')

app.app.run(host='0.0.0.0', port=8080)
"""


def onboarding(page):
    """Use virtual time, retaining the real first-login gates and database writes."""
    page.set_viewport_size(dict(width=390, height=844))
    button = page.locator("#appOnboardingDoneBtn")
    expect(button).to_be_disabled()
    page.uncheck("#appOnboardingEnabledChk")
    for step in range(8):
        active = page.locator(".app-onboarding-panel:visible")
        expect(active.locator(".guide-index")).to_contain_text(f"{step+1} / 8")
        expect(button).to_be_disabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.clock.fast_forward(int(active.get_attribute("data-duration"))+800)
        expect(button).to_be_enabled()
        button.click()
    expect(page.locator("#appOnboardingModal")).to_be_hidden()
    page.reload()
    expect(page.locator(".folder-tile-name").first).to_be_visible()
    expect(page.locator("#appOnboardingModal")).to_be_hidden()


def assert_fit(page, selectors):
    for selector in selectors:
        element = page.locator(selector).first
        expect(element).to_be_visible()
        assert element.evaluate("e=> e.scrollWidth <= e.clientWidth+1"), selector


def configure_nozzle(page, slot, diameter, profile=None, color=None):
    page.click(f'#nozzleRack button[data-slot="{slot}"]')
    page.select_option("#nozzleDiameter", diameter)
    if profile:
        page.select_option("#nozzleProfile", profile)
    if color:
        page.fill("#nozzleColor", color)
    page.click("#nozzleSave")
    expect(page.locator("#nozzleEditor")).to_be_hidden()


def private_presets(page):
    import json
    page.click("#editFilaments")
    expect(page.locator("#materialName")).to_contain_text("Bambu PLA Basic")
    model = page.locator("#materialMachine")
    nozzle = page.locator("#materialNozzle")
    expect(model).to_have_value("Bambu Lab H3C")
    expect(nozzle).to_have_value("0.4")
    models = model.locator("option").all_text_contents()
    assert len(models) == len(set(models)) and not any("nozzle" in name for name in models)
    nozzle.select_option("0.6")
    page.fill("#materialSearch", "PLA Basic")
    expect(page.locator("#materialRows")).to_contain_text("0.6 nozzle")
    expect(page.locator("#materialRows")).not_to_contain_text("0.4 nozzle")
    page.fill("#materialSearch", "")
    model.select_option("Bambu Lab A1")
    model.select_option("Bambu Lab H3C")
    nozzle.select_option("0.4")
    page.fill("#materialSearch", "PLA Basic")
    page.locator('#materialRows button[title="Bambu PLA Basic @BBL H3C"]').click()
    expect(page.locator("#materialName")).to_have_text("Bambu PLA Basic @BBL H3C")
    page.fill("#materialSearch", "")
    page.locator('.material-folder[data-family="ABS"]').click()
    expect(page.locator('#materialRows button[title]')).to_have_count(4)
    expect(page.locator('#materialRows')).to_contain_text("Bambu ABS-GF")
    page.fill("#materialSearch","PLA Basic")
    expect(page.locator('#materialRows')).to_contain_text("Bambu PLA Basic")
    page.fill("#materialSearch","")
    page.click("#materialRows .material-back")
    expect(page.locator('.material-folder[data-family="PETG"]')).to_be_visible()
    for lang, title, placeholder in (("en", "Filament library", "Search for filament"),
                                     ("fr", "Bibliothèque de filaments", "Rechercher un filament"),
                                     ("da", "Filamentbibliotek", "Søg efter filament")):
        page.evaluate("lang=>window.Fjord3DI18n.setLanguage(lang,{persist:false})", lang)
        expect(page.locator("#materialTitle")).to_have_text(title)
        expect(page.locator("#materialSearch")).to_have_attribute("placeholder", placeholder)
        expect(page.locator("#materialName")).to_contain_text("Bambu PLA Basic")
        assert_fit(page, ["#filamentDialog",".material-edit",".material-list"])
    page.fill("#materialRename","QA - Green")
    page.fill('[data-filament-key="filament_cost"]',"185,20")
    page.fill('[data-filament-key="default_filament_colour"]',"#228855")
    page.select_option("#materialVariant","1")
    page.fill('[data-filament-key="filament_flow_ratio"]',"0.967")
    page.select_option("#materialVariant","0")
    expect(page.locator('[data-filament-key="filament_flow_ratio"]')).not_to_have_value("0.967")
    page.click("#materialSave")
    expect(page.locator("#materialDelete")).to_be_visible()
    expect(page.locator("#materialName")).to_have_text("QA - Green")
    expect(page.locator("#materialRows .material-back")).to_contain_text("PLA")
    page.select_option("#materialVariant","1")
    expect(page.locator('[data-filament-key="filament_flow_ratio"]')).to_have_value("0.967")
    page.click("#materialUse")
    expect(page.locator("#sliceFilamentProfileSelect")).to_have_value("QA - Green")
    expect(page.locator("#plateFirstColor input")).to_have_value("#228855")
    page.click("#editFilaments")
    expect(page.locator("#materialDelete")).to_be_visible()
    page.fill('[data-filament-key="filament_cost"]',"121")
    page.click("#materialSave")
    expect(page.locator("#materialStatus")).to_contain_text("gemt")
    page.locator("#materialFiles").set_input_files({
        "name":"batch.json","mimeType":"application/json",
        "buffer":json.dumps([dict(name="QA - Amber", inherits="QA - Green", default_filament_colour=["#ff9022"])]).encode()
    })
    expect(page.locator("#materialStatus")).to_contain_text("Import gennemført")
    expect(page.locator("#materialName")).to_have_text("QA - Amber")
    expect(page.locator('[data-filament-key="filament_cost"]')).to_have_value("121")
    page.click("#materialUse")
    expect(page.locator("#plateFirstColor input")).to_have_value("#ff9022")
    page.click("#editFilaments")
    expect(page.locator("#materialDelete")).to_be_visible()
    page.click("#materialDelete")
    expect(page.locator("#materialStatus")).to_contain_text("slettet")
    page.click("#materialClose")
    expect(page.locator("#sliceFilamentProfileSelect option", has_text="QA - Amber")).to_have_count(0)
    configure_nozzle(page, 1, "0.4", "Bambu PLA Basic @BBL H3C")
    configure_nozzle(page, 1, "0.6")
    expect(page.locator("#sliceFilamentProfileSelect option", has_text="QA - Green")).to_have_count(0)
    configure_nozzle(page, 1, "0.4")
    expect(page.locator("#sliceFilamentProfileSelect option", has_text="QA - Green")).to_have_count(1)


def check_layer_toolpaths(page):
    # Exercise the actual browser worker with variable dimensions and travel.
    program = """; filament_colour = #112233;#778899
; filament_diameter = 1.75,2.85
; filament_flow_ratio = 1.0,0.92
G90
M83
; CHANGE_LAYER
; Z_HEIGHT: 0.18
; LAYER_HEIGHT: 0.18
; FEATURE: Inner wall
; LINE_WIDTH: 0.48
M204 S200
G1 F6000
G1 X20 Y0 E1
; LINE_WIDTH: 0.51
M220 S50
G1 X20 Y20 E1
G1 X0 Y20 F30000
T1
; CHANGE_LAYER
; LAYER_HEIGHT: 0.24
; FEATURE: Outer wall
G2 X20 Y20 I10 J0 E2 F3600
; MACHINE_END_GCODE_START
G1 X200 Y200 E1"""
    page.route("**/qa/sample.gcode", lambda r: r.fulfill(content_type="text/plain", body=program))
    result = page.evaluate("""() => new Promise((resolve,reject) => {
        const worker = new Worker(document.getElementById("layerDialog").dataset.worker);
        worker.onerror = err => reject(Error(err.message));
        worker.onmessage = ({data}) => {
            worker.terminate();
            if (data.error) return reject(Error(data.error));
            resolve({...data,layers:data.layers.map(l => ({z:l.z,paths:Array.from(l.paths)}))});
        };
        worker.postMessage("/qa/sample.gcode");
    })""")
    first, second = result["layers"]
    assert result["stride"] == 12
    assert result["colors"] == ["#112233", "#778899"]
    assert first["z"] == 0.18 and second["z"] == 0.42
    assert len(first["paths"]) == 36
    assert [round(first["paths"][i], 2) for i in (6, 7, 18, 19)] == [0.48, 0.18, 0.51, 0.18]
    assert first["paths"][-7:-4] == [0, 0, 0]
    assert second["paths"][-10:-7] == [20, 20, 1]
    assert len(second["paths"]) > 12 and result["maxX"] == 20
    assert result["segments"] == len(second["paths"]) // 12 + 3
    # Modal feed in mm/min, override, corner braking and travel exclusion.
    assert first["paths"][8::12] == [100**2, 50**2, 0]
    assert first["paths"][9:12] == [8000, 0, 9**2]
    assert first["paths"][22:24] == [9**2, 0]
    assert result["maxSpeed"] == 100
    assert all(v == 30**2 for v in second["paths"][8::12])
    # Tool 1 does not report a width. Its arc is 10*pi mm long. Its
    # extrusion must not be double-counted when tessellating that arc.
    import math
    area=2*math.pi*(2.85/2)**2/(.92*10*math.pi)
    expected=area/.24+.24*(1-math.pi/4)
    assert result["estimated"]==1 and result["fallback"]==0
    assert all(abs(w-expected)<1e-5 for w in second["paths"][6::12])
    assert all(abs(h-.24)<1e-5 for h in second["paths"][7::12])


def check_library_previews(page):
    preview = page.locator("#folderList .folder-thumbnail img").first
    expect(preview).to_be_visible()
    assert preview.bounding_box()["height"] >= 70
    zoom = page.locator(".folder-tile-zoom").first
    zoom.press("Enter")
    dialog = page.locator("#folderPreviewDialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("Test.stl", exact=True)).to_be_visible()
    expect(dialog.locator("#openPreviewFolder")).to_be_in_viewport()
    page.keyboard.press("Escape")
    expect(zoom).to_be_focused()

    page.click("#mapperSelectPrintReadyBtn")
    page.locator(".folder-tile-main").first.press("Space")
    expect(preview).to_be_visible()
    expect(page.locator("#mapperSelectPrintReadyBtn")).to_be_enabled()
    page.click("#mapperSelectExitBtn")

    expect(page.locator("#newUploadsOverlayCount")).to_have_text("1")
    page.click("#newUploadsOverlayToggle")
    page.get_by_role("button", name="Marker alle som set").click()
    expect(page.locator("#newUploadsOverlay")).to_be_hidden()
    expect(page.locator(".folder-new-badge, .file-new-badge")).to_have_count(0)
    assert page.request.get(urljoin(page.url, "/api/files/unseen-summary")).json()["total"] == 0


def check_makerworld(page):
    probe_stage(page)
    # Aligned surfaces. The hidden one is both nearer the ray and within
    # the brush radius, and both have existing subdivided paint.
    page.evaluate("""async () => {
        const T=await import("/static/vendor/three/build/three.module.min.js");
        const geometry=new T.BufferGeometry(), api=window.slicePaint;
        const positions=[1,0].flatMap(z=>[-1,-1,z, 1,-1,z, 0,1,z]);
        geometry.setAttribute("position",new T.Float32BufferAttribute(positions,3));
        geometry.computeVertexNormals();
        const mesh=new T.Mesh(geometry), part={structure:[{ranges:[[0,0,1],[1,1,1]]}]};
        const ranges=[[1,1,1]], colors=["#ffffff","#000000","#aedc99"];
        const ray=new T.Raycaster(new T.Vector3(0,0,5),new T.Vector3(0,0,-1));
        const paint={0:"48483",1:"84843"};
        api.display(T,mesh,paint,colors);
        api.isolate(mesh,ranges);
        function check() {
            const {start,count}=mesh.children[0].geometry.drawRange;
            const hits=ray.intersectObject(mesh,false);
            if (start!==12 || count!==12 || hits.length!==1 || hits[0].faceIndex!==1)
                throw Error("Hidden 3MF object remained visible or pickable");
        }
        check();
        api.display(T,mesh,paint,colors);
        check();
        for (const mode of ["height","sphere","brush","selection","face","plane","smart","fill"]) {
            const values={0:2};
            api.apply(T,mesh,part,values,ray,{choice:3,radius:20,angle:180,mode},ranges);
            if (values[0]!==2 || values[1]!==3) throw Error(mode+" changed the wrong object");
        }
        api.isolate(mesh,null);
        if (ray.intersectObject(mesh,false).length!==2 || mesh.children[0].geometry.drawRange.count!==24)
            throw Error("3MF detailed paint was not restored");
        api.display(T,mesh,null,colors);
        geometry.dispose();
        mesh.material.dispose();
    }""")
    page.set_viewport_size(dict(width=390, height=844))
    if page.is_visible("#mapperAddLinkBtn"):
        page.click("#mapperAddLinkBtn")
    else:
        page.click("#mapperMenuBtn")
        page.click("#mapperMenuAddLink")
    link = "https://makerworld.com/en/models/123-test#profileId-"
    page.fill("#externalLinkInput", link + "33")
    expect(page.locator("#mwPreview")).to_be_visible()
    expect(page.locator("#mwDownload")).to_be_disabled()
    page.fill("#externalLinkInput", link + "11")
    expect(page.locator("#mwProfile")).to_have_value("11")
    page.select_option("#mwProfile", "22")
    expect(page.locator("#mwSource")).to_have_attribute("href", "https://makerworld.com/en/models/123#profileId-22")
    assert_fit(page, [".external-link-modal-card", "#mwActions"])
    page.click("#mwOpen")
    assert_fit(page, ["#mwLogin"])
    page.fill("#mwEmail", "qa@example.test")
    page.fill("#mwPassword", "demo-only")
    page.click("#mwConfirm")
    expect(page.locator("#mwCode")).to_be_visible()
    expect(page.locator("#mwPassword")).to_have_value("")
    page.fill("#mwCode", "012345")
    with page.expect_response("**/api/makerworld/import") as response:
        page.click("#mwConfirm")
    assert response.value.status == 201, response.value.text()
    expect(page.locator("#sliceModalFileName")).to_have_text("Testklods - 22.3mf")
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.wait_for_selector("#slicePreviewCanvas:not([aria-busy])")
    if page.is_visible("#lanLater"):
        page.click("#lanLater")
    expect(page.locator("#plateTree .tree-native")).to_have_count(2)
    page.click("#sliceToolPaintBtn")
    assert paint_range(page)==[0,36]
    if page.is_disabled("#paintSelection"):
        page.click("#paintAdd")
    page.click("#paintSelection")
    expect(page.locator("#paintCount")).to_have_text("12 malede trekanter")
    page.click("#paintFinish")
    assert paint_range(page)==[0,72]
    page.locator("#plateTree .tree-native").last.evaluate("e=>e.click()")
    page.click("#sliceToolPaintBtn")
    assert paint_range(page)==[36,36]
    expect(page.locator("#paintCount")).to_have_text("0 malede trekanter")
    expect(page.locator("#paintBack")).to_be_disabled()
    page.click("#paintSelection")
    page.click("#paintClear")
    expect(page.locator("#paintCount")).to_have_text("0 malede trekanter")
    page.click("#paintFinish")
    page.locator("#plateTree .tree-native").first.evaluate("e=>e.click()")
    page.click("#sliceToolPaintBtn")
    expect(page.locator("#paintCount")).to_have_text("12 malede trekanter")
    page.click("#paintFinish")
    print("Mobile MakerWorld profile, verification, import and isolated paint on one plate OK")


def check_model_viewer(page):
    """Use one real WebGL context for the rotating card and the full dialog."""
    from io import BytesIO
    from PIL import Image, ImageChops, ImageStat

    stl = page.locator('.file-card[data-file-id="1"] .file-preview')
    canvas = stl.locator("canvas.model-turntable")
    page.mouse.move(2, 2)
    stl.locator("img").evaluate("img => img.decode()")
    poster = Image.open(BytesIO(stl.screenshot())).convert("RGB")
    # Freeze just the first frame to compare the actual server PNG with WebGL at card size.
    page.evaluate("""() => {
        const build = window.FjordTurntable.create;
        window.FjordTurntable.create = (...args) => {
            window.FjordTurntable.create = build;
            const frame = build(...args);
            const draw = frame.draw;
            frame.draw = angle => draw(window.playTurntable ? angle : 0);
            return frame;
        };
    }""")
    with page.expect_response(lambda r: "turntable=1" in r.url) as turn:
        stl.hover()
        expect(canvas).to_be_visible(timeout=12000)
    assert turn.value.ok and turn.value.headers.get("content-encoding") == "gzip"
    assert len(turn.value.body()) == 12 * 36
    frozen = Image.open(BytesIO(stl.screenshot())).convert("RGB")
    error = ImageStat.Stat(ImageChops.difference(poster, frozen)).mean
    assert max(error) < 3, error
    first = canvas.screenshot()
    page.evaluate("window.playTurntable = true")
    page.wait_for_timeout(350)
    assert first != canvas.screenshot()
    page.mouse.move(2, 2)
    expect(canvas).to_have_count(0)
    page.emulate_media(reduced_motion="reduce")
    stl.hover()
    page.wait_for_timeout(350)
    expect(canvas).to_have_count(0)
    stl.click()
    dialog = page.locator("#modelModal")
    expect(dialog).to_have_attribute("data-state", "ready", timeout=12000)
    expect(page.locator("#modelSizeX")).to_have_text("24 mm")
    expect(page.locator("#modelSizeY")).to_have_text("18 mm")
    expect(page.locator("#modelSizeZ")).to_have_text("8 mm")
    page.select_option("#modelUnit", "10")
    expect(page.locator("#modelSizeX")).to_have_text("240 mm")
    for action in ("Wire", "Spin", "Compare"):
        button = page.locator("#model"+action)
        button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
        button.click()
    page.click("#modelExpand")
    expect(page.locator("#modelModal.expanded")).to_be_visible()
    page.click("#modelExpand")
    page.click('.model-views [data-view="front"]')
    expect(dialog.locator('[data-view="front"]')).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.emulate_media(reduced_motion="no-preference")
    page.locator('.file-card[data-file-id="2"] .file-preview').click()
    expect(dialog).to_have_attribute("data-state", "ready", timeout=12000)
    expect(page.locator("#modelSizeX")).to_have_text("16 mm")
    expect(page.locator("#modelSourceUnits")).to_be_hidden()
    expect(page.locator("#modelSlice")).to_be_visible()
    for w,h in ((320,700),(390,844),(844,390),(1520,950)):
        page.set_viewport_size(dict(width=w,height=h))
        assert_fit(page, ["#modelModal", ".model-head", ".model-bottom"])
        for control in ("#modelSlice", "#modelCompare", "#modelFit", "#closeModelModalBtn"):
            expect(page.locator(control)).to_be_in_viewport(ratio=.99)
    page.click("#closeModelModalBtn")
    expect(dialog).to_be_hidden()
    print("STL and 3MF viewer, dimensions, controls, animation and reduced motion OK", flush=True)


def check_app_icons(page):
    manifest_url = urljoin(page.url, page.locator('link[rel="manifest"]').get_attribute("href"))
    response = page.request.get(manifest_url)
    assert response.ok
    manifest = response.json()
    assert manifest["name"] == "Fjord3D"
    assert manifest["icons"]
    for icon in manifest["icons"]:
        src = urljoin(manifest_url, icon["src"])
        assert src.startswith(urljoin(page.url, "/static/"))
        image = page.request.get(src)
        content = image.body()
        assert image.ok and content.startswith(b"\x89PNG")
        size = (int.from_bytes(content[16:20], "big"), int.from_bytes(content[20:24], "big"))
        assert icon["sizes"] == f"{size[0]}x{size[1]}"


def slice_plate(page, match=False):
    connected = bool(page.input_value("#spoolPrinter"))
    page.click("#sliceModalStartBtn")
    if connected or match:
        page.wait_for_selector("#spoolMatches select")
        if match:
            expect(page.locator("#spoolMatches select")).to_have_count(2)
            page.click("#spoolApply")
        else:
            page.click("#spoolOffline")


def use_manual_profile(page):
    if page.input_value("#spoolPrinter"):
        page.select_option("#spoolPrinter", "")
    expect(page.locator("#slicePrinterSelect")).to_be_enabled()


def check_painted_project(page):
    """Use actual touch-sized controls and let Studio slice the reopened 3MF."""
    # A large flat region spans two volumes with a shared edge. Stop at
    # the volume boundary and at a painted face, even with a 180° limit.
    page.evaluate("""async () => {
        const T = await import("/static/vendor/three/build/three.module.min.js");
        const mesh = new T.Mesh(new T.PlaneGeometry(100, 100, 100, 100).toNonIndexed());
        const part = {structure:[{ranges:[[0,0,10000],[1,10000,10000]]}]};
        const ray = {intersectObject:()=>[{faceIndex:0}]};
        const paint = {5000:3}, settings = {mode:"smart", choice:2, angle:180, protect:true};
        window.slicePaint.apply(T, mesh, part, paint, ray, settings);
        if (Object.keys(paint).length!==10000 || paint[5000]!==3 || paint[10000])
            throw Error("Smart fill crossed the volume or color boundary");
        window.slicePaint.apply(T, mesh, part, paint, ray, {...settings,protect:false,choice:1});
        if (Object.keys(paint).length) throw Error("Smart fill stopped with protection disabled");
        mesh.geometry.dispose();
        mesh.material.dispose();

        // Both thin sheets face the camera and both lie within the radius.
        // Only the two connected triangles on the nearest sheet may change.
        const sheet = new T.BufferGeometry(), vertices = [];
        for (const z of [0,-.05]) vertices.push(-5,-5,z,5,-5,z,5,5,z,-5,-5,z,5,5,z,-5,5,z);
        sheet.setAttribute("position",new T.Float32BufferAttribute(vertices,3));
        sheet.computeVertexNormals();
        const sheets = new T.Mesh(sheet), marks = {};
        const brush = new T.Raycaster(new T.Vector3(1,0,50),new T.Vector3(0,0,-1));
        window.slicePaint.apply(T,sheets,{},marks,brush,{mode:"brush",radius:3,choice:2});
        if (Object.keys(marks).join()!=="0,1") throw Error("Round brush crossed layers or stopped at a seam");
        brush.ray.origin.x=3;
        window.slicePaint.apply(T,sheets,{},marks,brush,{mode:"brush",radius:1,choice:4});
        const kinds=window.slicePaint.supportKinds(marks);
        if (!kinds.normal || !kinds.tree) throw Error("Support type changed existing strokes");
        window.slicePaint.display(T,sheets,marks,["#ddd","#00f","#f00","#0f"]);
        if (sheet.attributes.color.getW(0)!==0 || !sheets.material.alphaTest || !sheets.children.length)
            throw Error("Source and detail surfaces compete for depth");
        window.slicePaint.display(T,sheets,{},["#ddd"]);
        if (sheet.attributes.color.getW(0)!==1 || sheets.children.length) throw Error("Erase left a hole");
        sheet.dispose();
        sheets.material.dispose();
    }""")
    page.set_viewport_size(dict(width=390, height=844))
    page.click('.quick-slice[data-file-id="1"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.select_option("#spoolPrinter", "TESTPRINTER")
    page.click('[data-spool="0/0"]')
    page.select_option("#spoolTarget", "add")
    page.click('[data-spool="1/0"]')
    page.wait_for_selector("#slicePreviewCanvas:not([aria-busy])")
    page.click("#sliceToolMoveBtn")
    page.fill("#geoX", "24")
    page.click("#sliceToolPaintBtn")
    page.select_option("#paintMode", "smart")
    page.locator("#paintAngle").fill("25")
    page.click("#slicePreviewCanvas")
    expect(page.locator("#paintCount")).to_have_text("2 malede trekanter")
    page.click("#paintBack")
    page.locator("#paintAngle").fill("100")
    page.click("#slicePreviewCanvas")
    expect(page.locator("#paintCount")).to_have_text("12 malede trekanter")
    page.click("#paintBack")
    page.select_option("#paintMode", "brush")
    page.click("#slicePreviewCanvas")
    expect(page.locator("#paintBack")).to_be_enabled()
    page.click("#paintBack")
    page.click("#paintForward")
    page.click("#paintClear")
    expect(page.locator("#paintCount")).to_have_text("0 malede trekanter")
    page.click("#paintBack")
    page.click("#paintFinish")
    page.click("#renameWorkPlate")
    page.fill("#plateName", "Stander og låg")
    page.keyboard.press("Enter")
    expect(page.locator("#plateLabels span.named")).to_have_text("01 · Stander og låg")
    page.click("#sliceSaveProject")
    page.fill("#saveProjectName", "Min første model")
    with page.expect_response("**/api/slice/projects") as saved:
        page.click("#saveProjectConfirm")
    assert saved.value.status == 201, saved.value.text()
    item = saved.value.json()["item"]
    assert item["filename"].endswith(".3mf") and not item["filename"].endswith(".gcode.3mf")
    plate, = saved.value.request.post_data_json["plates"]
    assert [row["color"].upper() for row in plate["rows"]] == ["#1177AA", "#EE5522"]
    paint = plate["models"][0]["paint"]
    assert any(isinstance(v, str) and len(v) > 4 for v in paint.values())
    expect(page.locator("#saveProjectDownload")).to_be_visible()
    import io
    import zipfile
    saved_file = page.request.get(urljoin(page.url, item["download_url"]))
    with zipfile.ZipFile(io.BytesIO(saved_file.body())) as archive:
        assert all(plate["rows"][0]["source"]["serial"].encode() not in archive.read(n) for n in archive.namelist())
    page.click("#saveProjectDone")
    page.click("#sliceModalCloseBtn")
    fid = item["id"]
    page.locator(f'[data-file-id="{fid}"][data-action="open-info"]').click()
    page.click("#fileInfoSliceBtn")
    page.wait_for_selector("#sliceSaveProject:enabled")
    expect(page.locator("#geoX")).to_have_value("24")
    expect(page.locator("#plateLabels span.named")).to_have_text("01 · Stander og låg")
    expect(page.locator("#plateTree")).to_contain_text("Stander og låg")
    with page.expect_response("**/api/slice/lan/filaments") as inventory:
        page.click("#sliceModalStartBtn")
    assert inventory.value.ok
    pickers = page.locator("#spoolMatches select")
    expect(pickers).to_have_count(2)
    expect(page.locator("#spoolMatches .confirmed .match-result b")).to_have_text(["Valgt spole", "Valgt spole"])
    assert_fit(page, ["#spoolMatch", "#spoolMatches"])
    expect(pickers.first.locator("option:checked")).to_contain_text("Auto · A1")
    expect(pickers.last.locator("option:checked")).to_contain_text("Auto · B1")
    pickers.first.select_option("1/0@1")
    expect(pickers.last.locator("option:checked")).not_to_contain_text("B1")
    pickers.first.select_option("")
    endpoint = f"**/api/files/{fid}/slice"
    # Swap a spool between user approval and enqueue. The dialog must re-open.
    page.route(endpoint, lambda r:r.fulfill(status=409,json=dict(ok=False, error="Testskift", resync=True)),times=1)
    with page.expect_response("**/api/slice/lan/filaments"):
        page.click("#spoolApply")
    expect(page.locator("#spoolMachine")).to_contain_text("Testskift")
    with page.expect_response(endpoint) as result:
        page.click("#spoolApply")
    assert result.value.ok, result.value.text()
    body = result.value.request.post_data_json
    assert body["plate"]["paint"] == paint and body["source_model"] == 1
    assert body["geometry"]["x"] == 24 and body["plate"]["extruders"] == [2, 1]
    assert body["filament_match"]["choices"] == [dict(key="0/0", position=0), dict(key="1/0", position=1)]
    expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=60000)
    base = urljoin(page.url, "/").rstrip("/")
    output = page.request.get(f"{base}/api/files/{fid}/slice-result").json()["item"]
    review = page.request.post(base+"/api/slice/lan/plan",
        data=dict(serial=body["filament_match"]["serial"], file_id=output["id"]),
        headers={"Origin":base,"X-Fjord3D-LAN":"1"}).json()
    assert review.get("matched") and not review["changed"], review.get("error")
    assert review["choices"] == [[0, 0], [1, 0]]
    print("Paint, smart fill, saved 3MF, fresh AMS review and reversed H2D routing OK")


def check_nozzle_regions(page):
    """Two equal hotends must be swappable without changing the infill route."""
    page.set_viewport_size(dict(width=1420,height=940))
    page.click('.quick-slice[data-file-id="1"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.wait_for_selector("#slicePreviewCanvas:not([aria-busy])")
    if page.is_visible("#lanLater"):
        page.click("#lanLater")
    page.click('[data-workspace="setup"]')
    use_manual_profile(page)
    page.select_option("#slicePrinterSelect",label="Bambu Lab H2D")
    page.click('[data-workspace="process"]')
    expect(page.locator("#nozzleRegionsTab")).to_be_hidden()
    page.click('[data-workspace="printer"]')
    page.click("#lanConnect")
    wizard(page, "AREATEST", "H3C")
    page.click('[data-workspace="setup"]')
    page.select_option("#spoolPrinter", "AREATEST")
    expect(page.locator("#slicePrinterSelect")).to_be_disabled()
    configure_nozzle(page, 1, "0.2", "Bambu PLA Basic @BBL H3C 0.2 nozzle", "#008833")
    page.click('[data-workspace="process"]')
    page.click("#nozzleRegionsTab")
    toggle = page.locator("#nozzleRegionsEnabled")
    expect(toggle).not_to_be_checked()
    toggle.check()
    primary = page.locator("#region-wall_filament")
    solid = page.locator("#region-solid_infill_filament")
    sparse = page.locator("#region-sparse_infill_filament")
    expect(primary.locator("option")).to_have_text(["0,2 mm", "0,8 mm"])
    expect(page.locator("#nozzleRegions input[type=color]")).to_have_count(0)
    expect(page.locator("#region-support_interface_filament")).to_be_disabled()
    page.check("#regionSupport")
    expect(page.locator("#region-support_interface_filament")).to_be_enabled()
    page.uncheck("#regionSupport")
    primary.select_option("0.8")
    expect(page.locator("#sliceNozzleLeftDiameterSelect")).to_have_value("0.8")
    toggle.uncheck()
    expect(page.locator("#sliceNozzleLeftDiameterSelect")).to_have_value("0.2")
    expect(page.locator("#plateFirstColor input")).to_have_value("#008833")
    page.click('[data-workspace="setup"]')
    for key in ("32/1","32/2"):
        page.select_option("#spoolTarget","add")
        page.click(f'[data-spool="{key}"]')
    page.select_option("#plateMode","objects")
    page.click('[data-workspace="process"]')
    page.click("#nozzleRegionsTab")
    toggle.check()
    expect(page.locator("#regionStatus")).to_contain_text("maling eller objektlisten")
    expect(solid).to_be_disabled()
    toggle.uncheck()
    expect(page.locator("#plateMode")).to_have_value("objects")
    page.click('[data-workspace="setup"]')
    page.select_option("#plateMode","roles")
    page.click('[data-workspace="process"]')
    page.click("#nozzleRegionsTab")
    toggle.check()
    solid.select_option("0.2")
    sparse.select_option("0.8")
    expect(page.locator("#nozzleRack")).to_be_hidden()
    expect(page.locator("#plateRows legend")).to_have_text(["Filament 2 · 0,2 mm","Filament 3 · 0,8 mm"])
    expect(page.locator("#route-solid_infill_filament")).to_contain_text("Hotend 1, Hotend 2")
    # Missing data blocks matching. When one identical hotend is removed,
    # the explicit second selection cannot fall back to the primary.
    def remove_tool(route):
        response = route.fetch()
        data = response.json()
        data["spools"] = [s for s in data["spools"] if s["key"]!="32/1"]
        route.fulfill(json=data)

    url = "**/api/slice/lan/filaments"
    page.route(url, remove_tool, times=1)
    page.click("#regionRefresh")
    expect(solid).to_have_value("?")
    expect(page.locator("#regionStatus")).to_contain_text("Vælg en monteret dyse igen")
    page.route(url, lambda route: route.fulfill(json=dict(ok=False, error="Offline"),status=503), times=1)
    page.click("#regionRefresh")
    expect(page.locator("#regionStatus")).to_contain_text("Kunne ikke hente")
    expect(primary).to_be_disabled()
    page.click("#regionRefresh")
    expect(primary).to_be_enabled()
    expect(solid).to_have_value("?")
    expect(sparse).to_have_value("0.8")
    solid.select_option("0.2")
    page.click("#sliceSaveProject")
    page.fill("#saveProjectName", "Tre dyser")
    with page.expect_response("**/api/slice/projects") as saved:
        page.click("#saveProjectConfirm")
    assert saved.value.status == 201, saved.value.text()
    saved_plate, = saved.value.request.post_data_json["plates"]
    assert [r["color"].upper() for r in saved_plate["rows"]] == ["#008833", "#F12010", "#000000"]
    assert saved_plate["roles"]["solid_infill_filament"] == 2
    assert saved_plate["roles"]["sparse_infill_filament"] == 3
    page.click("#saveProjectDone")
    page.set_viewport_size(dict(width=390,height=844))
    assert_fit(page, ["#nozzleRegions", "#regionSizes"])
    page.click("#sliceModalStartBtn")
    picks = page.locator("#spoolMatches select")
    expect(picks).to_have_count(3)
    expect(page.locator("#spoolOffline")).to_be_hidden()
    options = picks.evaluate_all("els=>els.map(e=>Array.from(e.options,x=>x.value))")
    assert all(set(o)=={"", "32/0@16", "32/1@17"} for o in options[:2]), options
    assert options[2] == ["", "32/2@18"]
    expect(picks.first.locator("option").first).to_contain_text("Auto · Hotend 1")
    expect(picks.nth(1).locator("option").first).to_contain_text("Auto · Hotend 2")
    expect(picks.nth(2).locator("option").first).to_contain_text("Auto · Hotend 3")
    expect(page.locator("#spoolMatches .confirmed")).to_have_count(3)
    picks.first.select_option("32/1@17")
    expect(picks.nth(1).locator("option").first).to_contain_text("Auto · Hotend 1")
    assert_fit(page, ["#spoolMatch", "#spoolMatches"])
    with page.expect_response(lambda r:r.url.endswith("/slice")) as job:
        page.click("#spoolApply")
    assert job.value.ok, job.value.text()
    plate = job.value.request.post_data_json["plate"]
    assert plate["nozzle_slots"] == [2,1,3]
    assert [r["color"] for r in plate["rows"]] == ["#F12010", "#008833", "#000000"]
    expect(page.locator("#nozzleResult")).to_be_visible(timeout=60000)
    page.click("#nozzleResult summary")
    expect(page.locator("#nozzleReport strong")).to_have_text(["0,10 mm", "0,10 mm", "0,40 mm"])
    expect(page.locator("#nozzleReport")).to_contain_text("Vægge · Hotend 2")
    base = urljoin(page.url, "/").rstrip("/")
    result = page.request.get(base+"/api/files/1/slice-result").json()["item"]
    review = page.request.post(base+"/api/slice/lan/plan", data=dict(serial="AREATEST", file_id=result["id"]),
                               headers={"Origin":base,"X-Fjord3D-LAN":"1"}).json()
    assert review.get("matched") and review["choices"] == [[32,1],[32,0],[32,2]], review.get("error")
    assert [m["position"] for m in review["plate"]["materials"]] == [17,16,18]
    page.click('[data-workspace="setup"]')
    use_manual_profile(page)
    page.select_option("#slicePrinterSelect",label="Bambu Lab H2D")
    expect(page.locator("#nozzleRegionsTab")).to_be_hidden()
    expect(toggle).not_to_be_checked()
    page.select_option("#slicePrinterSelect",label="Bambu Lab H3C")
    expect(toggle).not_to_be_checked()
    print("H3C live inventory, manual match, actual layers and physical print plan OK")


def check_profile_nozzle_regions(page):
    """Keep the saved H3C disconnected and slice with diameters it does not have."""
    expect(page.locator("#spoolPrinter")).to_have_value("")
    configure_nozzle(page, 1, "0.4", "Bambu PLA Basic @BBL H3C", "#128899")
    page.click('[data-workspace="process"]')
    page.click("#nozzleRegionsTab")
    page.check("#nozzleRegionsEnabled")
    primary = page.locator("#region-wall_filament")
    sparse = page.locator("#region-sparse_infill_filament")
    expect(primary.locator("option")).to_have_text(["0,2 mm", "0,4 mm", "0,6 mm", "0,8 mm"])
    expect(page.locator("#regionRefresh")).to_be_hidden()
    expect(page.locator("#regionStatus")).to_contain_text("slice uden printer")
    slots = page.locator("#amsSlots select")
    page.check("#regionSupport")
    page.select_option("#region-support_filament", "0.8")
    expect(slots).to_have_count(2)
    page.uncheck("#regionSupport")
    expect(slots).to_have_count(0)
    sparse.select_option("0.6")
    assert_fit(page, ["#nozzleRegions", "#regionSizes"])

    # The connected printer only reports 0.2 and 0.8. Switching to it must
    # block this plan without erasing the user's manual choices.
    page.click('[data-workspace="setup"]')
    page.select_option("#spoolPrinter", "AREATEST")
    page.click('[data-workspace="process"]')
    page.click("#nozzleRegionsTab")
    expect(primary).to_be_enabled()
    expect(primary).to_have_value("?")
    expect(sparse).to_have_value("?")
    page.click('[data-workspace="setup"]')
    use_manual_profile(page)
    lookups = []

    def observe(request):
        if request.url.endswith("/lan/filaments"):
            lookups.append(request.url)

    page.on("request", observe)
    expect(page.locator("#manualAmsPlan")).to_be_visible()
    expect(page.locator("#plateMode")).to_be_hidden()
    page.click('[data-workspace="process"]')
    page.click("#nozzleRegionsTab")
    expect(primary).to_have_value("0.4")
    expect(sparse).to_have_value("0.6")
    expect(slots).to_have_count(2)
    expect(page.locator("#route-sparse_infill_filament")).to_contain_text("F2 · Bambu PLA Basic")
    with page.expect_response(lambda r:r.url.endswith("/slice")) as job:
        page.click("#sliceModalStartBtn")
    assert job.value.ok, job.value.text()
    body = job.value.request.post_data_json
    plate = body["plate"]
    assert plate["profile_only"] is True and "filament_match" not in body
    assert "x-fjord3d-lan" not in job.value.request.headers
    assert plate["nozzle_slots"] == [1, 2]
    assert [r["diameter"] for r in plate["rows"]] == ["0.4", "0.6"]
    assert all(r["color"] == "#128899" and "source" not in r for r in plate["rows"])
    assert plate["roles"]["sparse_infill_filament"] == 2 and plate["roles"]["support_filament"] == 1
    expect(page.locator("#spoolMatch")).to_be_hidden()
    expect(page.locator("#nozzleResult")).to_be_visible(timeout=60000)
    expect(page.locator("#resultLan")).to_be_hidden()
    expect(page.locator("#sliceResultDownloadLink")).to_be_visible()
    page.click("#nozzleResult summary")
    expect(page.locator("#nozzleReport")).to_contain_text("Vægge · F1")
    expect(page.locator("#nozzleReport")).to_contain_text("Infill · F2")
    page.remove_listener("request", observe)
    assert not lookups

    base = urljoin(page.url, "/").rstrip("/")
    result = page.request.get(base+"/api/files/1/slice-result").json()["item"]
    assert result["nozzle_report"]["profile_only"] is True
    headers = {"Origin": base, "X-Fjord3D-LAN": "1"}
    review = page.request.post(base+"/api/slice/lan/plan", data={"serial": "AREATEST", "file_id": result["id"]},
                               headers=headers)
    assert review.status == 400 and "ikke bekræftet" in review.json()["error"]
    # A missing live match must never silently select profile mode.
    for changes, text in [
        ({"plate": {k: v for k, v in plate.items() if k != "profile_only"}}, "H3C"),
        ({"filament_match": {}}, "enten en manuel H3C-profil"),
        ({"plate": dict(plate, nozzle_slots=[1, 1])}, "unik dyse"),
    ]:
        response = page.request.post(job.value.url, data={**body, **changes}, headers=headers)
        assert response.status == 400 and text in response.json()["error"], response.text()
    print("H3C profile-only area routing, tool changes and offline print restrictions OK")


def check_ring(page):
    """Render a real Studio annulus and check the image as well as the GPU data."""
    import io
    import re
    import zipfile
    import numpy as np
    from PIL import Image

    page.set_viewport_size(dict(width=390,height=844))
    page.click('.quick-slice[data-file-id="4"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.click('[data-workspace="setup"]')
    use_manual_profile(page)
    page.select_option("#slicePrinterSelect",label="Bambu Lab H3C")
    configure_nozzle(page, 1, "0.4", "Bambu PLA Basic @BBL H3C", "#00ae42")
    with page.expect_response(lambda r:r.url.endswith("/slice")) as job:
        slice_plate(page)
    assert job.value.ok,job.value.text()
    expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig",timeout=60000)
    # Explicit placement changes where Studio starts the bottom fill. The
    # widest line can sit on either side of the rounding threshold.
    # Compare the displayed range with the actual first layer of this print.
    download = page.request.get(urljoin(page.url, page.get_attribute("#sliceResultDownloadLink", "href")))
    assert download.ok
    with zipfile.ZipFile(io.BytesIO(download.body())) as archive:
        first_layer = archive.read("Metadata/plate_1.gcode").split(b"; CHANGE_LAYER", 2)[1]
    widths = [float(w) for w in re.findall(rb"^; LINE_WIDTH: ([0-9.]+)", first_layer, re.M)]
    assert widths and min(widths) == .5 and .606 <= max(widths) < .607, widths
    widest = f"{max(widths):.3f}".replace(".", ",")
    page.evaluate("""() => {
        const original=window.createLayerScene;
        window.createLayerScene=(modules,canvas,data,palette)=>{
            class Probe extends modules.THREE.Scene {
                onBeforeRender(renderer,scene,camera) {
                    const groups=scene.children.filter(g=>g.visible && g.geometry?.isInstancedBufferGeometry);
                    const first=groups[0].geometry.attributes.bead;
                    window.layersProbe={zoom:camera.zoom, width:first.getX(0), height:first.getY(0),
                        count:groups.reduce((total,g)=>total+g.geometry.instanceCount,0),
                        total:data.extrusions, ends:data.layers.map(l=>l.end),
                        moves:scene.children.some(o=>o.visible && o.type==="LineSegments")};
                    canvas.dataset.probeCount=String(layersProbe.count);
                    canvas.dataset.probeZoom=String(layersProbe.zoom);
                    canvas.dataset.probeMoves=String(layersProbe.moves);
                }
            }
            return original({...modules, THREE:{...modules.THREE,Scene:Probe}},canvas,data,palette);
        }
    }""")
    page.click("#openLayers")
    scene=page.locator("#layerScene")
    expect(scene).to_be_visible(timeout=20000)
    page.wait_for_selector("#layerScene[data-probe-count]",timeout=20000)
    probe=page.evaluate("window.layersProbe")
    assert probe["count"]==probe["total"]
    last=int(page.input_value("#layerRange"))
    assert last==45
    def select(i):
        page.locator("#layerRange").evaluate("(e,i)=>{e.value=i;e.dispatchEvent(new Event('input'))}",i)
        expect(scene).to_have_attribute("data-probe-count",str(probe["ends"][i-1]),timeout=20000)
    def photo():
        pixels=np.asarray(Image.open(io.BytesIO(scene.screenshot(timeout=25000))).convert("RGB"),dtype=int)
        # Only the green test filament, not the white rounded corners.
        return pixels[:,:,1] - pixels[:,:,0]
    def check_top(first):
        green=photo()
        ys,xs=np.where(green>115)
        # Exclude controls below the model. Pixel tests do not depend on
        # exact antialiasing, a particular GPU or the browser's DPI.
        keep=ys<green.shape[0]*.83
        ys,xs=ys[keep],xs[keep]
        radius=(xs.max()-xs.min())/2
        y,x=np.indices(green.shape)
        d=np.hypot(x-(xs.max()+xs.min())/2,y-(ys.max()+ys.min())/2)/radius
        assert (green[d<.21]<100).mean()>.995, "closed hole"
        solid=green[(.38<d)&(d<.82)]
        assert (solid>85).mean()>.992,"artificial gaps in the skin"
        if first:
            expect(page.locator("#layerMeasure")).to_contain_text(f"0,5–{widest} mm")
            expect(page.locator("#layerMeasure")).to_contain_text("Højde 0,2 mm")
        return d, np.median(solid)
    page.click("#layerTop")
    select(1)
    d,skin=check_top(True)
    select(last//2)
    green=photo()
    inside=green[(.38<d)&(d<.82)]
    assert (inside>skin*.86).mean()>.08 and (inside<skin*.78).mean()>.28, "open infill not visible"
    select(last)
    check_top(False)
    page.click("#layerSide")
    image=photo()
    ys,xs=np.where((image>85)&(np.indices(image.shape)[0]<image.shape[0]*.8))
    ratio=(ys.max()-ys.min()+1)/(xs.max()-xs.min()+1)
    assert abs(ratio-9/46)<.02,ratio
    before=page.evaluate("window.layersProbe")
    scene.hover()
    page.mouse.wheel(0,-350)
    expect(scene).not_to_have_attribute("data-probe-zoom",str(before["zoom"]))
    after=page.evaluate("window.layersProbe")
    assert after["width"]==before["width"]==.5 and abs(after["height"]-.2)<1e-6
    assert after["height"]==before["height"] and not after["moves"]
    page.check("#showMoves")
    expect(scene).to_have_attribute("data-probe-moves","true")
    page.uncheck("#layer3d")
    expect(page.locator("#toolpaths")).to_be_visible()
    page.click("#closeLayers")
    print("Ring sliced, dense bottom and top, round hole, infill, side view and zoom OK",flush=True)


def probe_stage(page):
    page.evaluate("""() => {
        if (window.stageProbe) return;
        const build=window.createSliceStage;
        window.createSliceStage=options=>{
            window.stageProbe=options.preview;
            return build(options);
        };
    }""")


def paint_range(page):
    return page.evaluate("""() => {
        const mesh=stageProbe.modelGroup.children[0], {start,count}=mesh.geometry.drawRange;
        return [start, Math.min(count,mesh.geometry.attributes.position.count)];
    }""")


def check_stage(page, touch=False, run_slice=True):
    """Hit-test the actual WebGL triangles and exercise the browser's input path."""
    probe_stage(page)
    page.click('.quick-slice[data-file-id="3"]')
    if page.is_visible("#lanLater"):
        page.click("#lanLater")
    page.wait_for_selector('#slicePreviewCanvas[data-plates="3"]:not([aria-busy])', timeout=20000)
    expect(page.locator("#plateLabels span:visible")).to_have_count(3)
    expect(page.locator("#plateTree .tree-native")).to_have_count(6)
    expect(page.locator("#sliceModalStartBtn")).to_be_enabled()
    if not touch:
        import base64
        import struct
        lines = b"".join(struct.pack("<Bhhhh", feature, 5000, 5000, 6000, 5500) for feature in range(4))
        page.evaluate("stageProbe.stage.slicing({stage:'Genererer væglinjer'})")
        expect(page.locator("#liveSliceScan")).to_be_visible()
        page.wait_for_function("!stageProbe.modelGroup.children[0].visible")
        page.evaluate("preview => stageProbe.stage.slicing({preview})",
                      {"z": 2.4, "lines": base64.b64encode(lines).decode("ascii")})
        expect(page.locator("#liveSliceFeatures span:visible")).to_have_count(4)
        expect(page.locator("#liveSliceZ")).to_have_text("Z 2.4 mm")
        page.evaluate("stageProbe.stage.slicing(null)")
        expect(page.locator("#liveSliceKey")).to_be_hidden()
        assert page.evaluate("stageProbe.modelGroup.children[0].visible")

    def visible_meshes():
        return page.evaluate("""() => {
            const {scene,modelGroup,bedMesh,plateGroup}=window.stageProbe;
            const objects=[];
            scene.traverseVisible(n=>{if(n.userData.partId) objects.push(n);});
            return [objects.length, objects.some(n=>n.parent===modelGroup),
                !!(bedMesh.visible || plateGroup?.visible)];
        }""")

    def set_camera_height(z):
        page.evaluate("""z => {
            const {camera,controls}=stageProbe;
            camera.position.z=z;
            controls.update();
        }""", z)

    original_z = page.evaluate("stageProbe.camera.position.z")
    set_camera_height(-100)
    assert visible_meshes() == [3, True, False]
    expect(page.locator("#plateLabels span:visible")).to_have_count(0)
    set_camera_height(original_z)
    assert visible_meshes() == [3, True, True]
    expect(page.locator("#plateLabels span:visible")).to_have_count(3)

    page.click("#sliceToolSupportBtn")
    expect(page.locator("#supportControls")).to_be_visible()
    expect(page.locator("#paintAdd")).to_be_hidden()
    assert visible_meshes() == [1, True, False]
    page.click("#supportBelow")
    expect(page.locator("#supportView")).to_have_text("Set nedefra")
    page.locator('#paintPalette [data-kind="brace"]').click()
    expect(page.locator("#braceGap")).to_have_value("0.15")
    page.select_option("#braceGap", "0.25")
    page.check("#multiSupport")
    expect(page.locator("#braceGap")).to_have_value("0.25")
    for kind in ("tree", "normal"):
        button = page.locator(f'#paintPalette [data-kind="{kind}"]')
        button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
    page.select_option("#paintMode", "brush")
    expect(page.locator("#paintSize")).to_be_visible()
    page.select_option("#paintMode", "smart")
    expect(page.locator("#paintAngle")).to_be_visible()
    page.uncheck("#multiSupport")
    page.click("#paintFinish")
    expect(page.locator("#sliceToolSplitBtn")).to_have_attribute("title", "opdel (Beta)")
    for start, finish in [("#sliceToolCutBtn", "#cutClose"), ("#sliceToolSplitBtn", "#splitClose"),
                          ("#sliceToolPaintBtn", "#paintFinish")]:
        page.click(start)
        expect(page.locator("#plateLabels span:visible")).to_have_count(0)
        expect(page.locator(".plate-navigator")).to_be_hidden()
        expect(page.locator("#sliceToolFitBtn")).to_have_attribute("aria-label", "Vis model")
        page.click("#sliceToolFitBtn")
        assert visible_meshes() == [1, True, False]
        page.click(finish)
        expect(page.locator("#sliceToolFitBtn")).to_have_attribute("aria-label", "Vis plade")
        expect(page.locator("#plateLabels span:visible")).to_have_count(3)
        assert visible_meshes() == [3, True, True]
    def stage():
        return page.evaluate("""() => {
            const {camera,scene,canvas,THREE:T}=window.stageProbe;
            const r=canvas.getBoundingClientRect();
            const meshes=scene.children.flatMap(n=>n.children).filter(m=>m.userData.partId);
            const parts=meshes.flatMap(mesh=>{
                let a=mesh.geometry.attributes.position;
                return [0,36].map(offset=>{
                    const b=new T.Box3();
                    for(let i=offset;i<offset+36;i++) b.expandByPoint(new T.Vector3().fromBufferAttribute(a,i));
                    const local=b.getCenter(new T.Vector3());
                    const pt=local.clone().applyMatrix4(mesh.matrixWorld).project(camera);
                    return {x:r.x+r.width*(1+pt.x)/2, y:r.y+r.height*(1-pt.y)/2,
                            local:local.toArray(), color:mesh.material.color.getHexString()};
                });
            });
            return {parts, camera:camera.matrixWorld.toArray(), tool:canvas.dataset.tool};
        }""")
    cdp = None
    if touch:
        cdp=page.context.new_cdp_session(page)
        cdp.send("Emulation.setTouchEmulationEnabled",{"enabled":True})
    def action(kind, point):
        if cdp:
            name={"down":"touchStart","move":"touchMove","up":"touchEnd"}[kind]
            cdp.send("Input.dispatchTouchEvent",dict(type=name,touchPoints=[] if kind=="up" else [dict(x=point[0],y=point[1])]))
        elif kind=="down":
            page.mouse.move(*point)
            page.mouse.down()
        elif kind=="move":
            page.mouse.move(*point)
        else:
            page.mouse.up()
    def drag(start, end, during=None):
        action("down",start)
        for t in (0.25,0.5,0.75,1):
            action("move", [a+t*(b-a) for a,b in zip(start,end)])
        if during:
            during()
        action("up",end)
    def values(tool="move"):
        return page.locator('#sliceGeometry [data-tool="'+tool+'"] input[type="number"]').evaluate_all("els=>els.map(e=>e.valueAsNumber)")
    initial=stage()
    assert len(initial["parts"])==6
    canvas=page.locator("#slicePreviewCanvas").bounding_box()
    for part in initial["parts"]:
        for dim,extent in (("x","width"),("y","height")):
            assert canvas[dim]<part[dim]<canvas[dim]+canvas[extent], part
    target=initial["parts"][3]
    point=(target["x"],target["y"])
    action("down",point)
    action("up",point)
    expect(page.locator("#slicePreviewCanvas")).to_have_attribute("data-tool","move")
    expect(page.locator("#sourcePlate")).to_have_value("2")
    expect(page.locator('.tree-plate.selected .tree-native[aria-pressed="true"]')).to_have_text("Del 2")
    expect(page.locator("#sliceToolMoveBtn")).to_have_attribute("aria-pressed","true")
    expect(page.locator(".slice-stage-tool-btn.active")).to_have_count(1)
    expect(page.locator('#sliceGeometry [data-tool]:visible')).to_have_count(1)
    tools=page.locator(".slice-stage-tool-strip").bounding_box()
    fields=page.locator("#sliceGeometry").bounding_box()
    assert tools["y"]+tools["height"]-1<=fields["y"]<=tools["y"]+tools["height"]+12
    current=stage()
    for a,b in zip(initial["parts"],current["parts"]):
        assert a["local"]==b["local"] and a["color"]==b["color"] and abs(a["x"]-b["x"])<1, (a,b)
    assert values()==[35,0,0], values()
    page.click("#sliceToolFitBtn")
    before=stage()
    target=before["parts"][3]
    point=(target["x"],target["y"])
    drag(point,(point[0]+22,point[1]+13))
    after=stage()
    assert after["camera"]==before["camera"]
    assert values()[2]==0 and all(a!=b for a,b in zip(values()[:2],(35,0)))
    assert abs(after["parts"][3]["x"]-target["x"]-22)<2
    assert abs(after["parts"][3]["y"]-target["y"]-13)<2
    for i,part in enumerate(before["parts"]):
        if i!=3: assert part==after["parts"][i]
    print("Three plates, single click and drag in XY OK",touch,values(),flush=True)
    for field,n in (("X",42),("Y",5),("Z",0)):
        page.fill("#geo"+field,str(n))
    assert values()==[42,5,0]
    def handle(tool,axis):
        path=page.locator('#stageGizmo [data-axis="'+axis+'"] .gizmo-hit')
        expect(path).to_be_visible()
        return path.evaluate("""(p,mode)=>{
            const len=p.getTotalLength(),m=p.getScreenCTM();
            const xy=t=>{const v=p.getPointAtLength(len*t).matrixTransform(m);return [v.x,v.y]};
            for(let f=(mode==="rotate"?.04:.8);f>0 && f<.9;f+=mode==="rotate"?.03:-.06){
                const a=xy(f);
                if(document.elementFromPoint(...a)!==p) continue;
                if(mode==="rotate")return [a,xy(f+.095)];
                const b=xy(1),c=xy(0);
                return [a,a.map((v,i)=>v+(b[i]-c[i])*0.35)];
            }
            throw Error("No uncovered path for "+p.parentElement.dataset.axis)
        }""",tool)
    for tool in ("move","rotate"):
        if tool=="rotate":
            page.click("#sliceToolRotateBtn")
        for idx,axis in enumerate("xyz"):
            before=stage()
            original=values(tool)
            def during():
                expect(page.locator("#stageGizmo g.engaged")).to_have_attribute("data-axis",axis)
                updated=values(tool)
                assert [i for i in range(3) if updated[i]!=original[i]]==[idx],(tool,axis,original,updated)
                changed=stage()
                assert changed["camera"]==before["camera"] and changed["tool"]==tool,(before["camera"],changed["camera"],changed["tool"])
                assert changed["parts"][2]==before["parts"][2]
            drag(*handle(tool,axis),during=during)
            assert stage()["tool"]==tool and stage()["camera"]==before["camera"]
            print("Handle",tool,axis,values(tool),flush=True)
        if tool=="move":
            for field,n in (("X",42),("Y",5),("Z",0)):
                page.fill("#geo"+field,str(n))
    page.click("#sliceToolResetRotationBtn")
    page.fill("#sliceRotateZInput","30")
    page.press("#sliceRotateZInput","Tab")
    assert values("rotate")==[0,0,30]
    page.click("#sliceToolViewBtn")
    before=stage()
    point=before["parts"][2]
    drag([point["x"],point["y"]],[point["x"]+50,point["y"]-15])
    after=stage()
    assert before["camera"]!=after["camera"] and after["tool"]=="view"
    page.click("#stageAll")
    page.locator(".tree-native").last.click()
    expect(page.locator("#sourcePlate")).to_have_value("3")
    expect(page.locator("#slicePreviewCanvas")).to_have_attribute("data-tool","move")
    assert values()==[35,0,0]
    page.locator(".tree-native").nth(3).click()
    expect(page.locator("#sourcePlate")).to_have_value("2")
    expect(page.locator("#geoX")).to_have_value("42")
    assert values("rotate")==[0,0,30]
    page.locator(".tree-native").nth(2).click()
    assert values("rotate")==[0,0,0]
    if run_slice:
        page.fill("#geoX","-41")
    page.locator(".tree-native").nth(3).click()
    assert values("rotate")==[0,0,30] and values()[0]==42
    if run_slice:
        page.fill("#geoX","43")
        page.locator(".tree-native").nth(2).click()
        assert values()[0]==-41
    if cdp:
        cdp.send("Emulation.setTouchEmulationEnabled",{"enabled":False})
        cdp.detach()
    page.click("#sliceToolPaintBtn")
    assert paint_range(page)==([0,36] if run_slice else [36,36])
    assert visible_meshes()==[1,True,False]
    page.click("#paintFinish")
    assert paint_range(page)==[0,72]
    if run_slice:
        with page.expect_response(lambda r:r.url.endswith("/slice")) as req:
            slice_plate(page)
        assert req.value.ok,req.value.text()
        payload=req.value.request.post_data_json
        assert payload["source_plate"]==2
        assert payload["rotation_z_degrees"]==0 and payload["geometry"]["x"]==0
        assert {edit["part"] for edit in payload["geometry"]["edits"]}=={0,1}
        expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=60000)
    print("Three plates, independent part, camera, tool priority, six handles and manual fields OK",flush=True)


def check_repair(page):
    """Declining keeps the original. Accepting opens a second library file."""
    page.set_viewport_size(dict(width=390, height=844))
    original = urljoin(page.url, "/api/files/5/download")
    raw = page.request.get(original).body()
    page.click('.quick-slice[data-file-id="5"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    if page.is_visible("#lanLater"):
        page.click("#lanLater")
    expect(page.locator("#meshRepairDialog")).to_be_visible(timeout=25000)
    expect(page.locator("#meshRepairTitle")).to_have_text("Manifoldfejl fundet")
    expect(page.locator("#meshRepairErrors")).to_contain_text("3 åbne kanter")
    page.click("#meshRepairNo")
    expect(page.locator("#sliceModalFileName")).to_contain_text("Test med hul")
    page.click("#checkSurface")
    page.click("#meshRepairYes")
    expect(page.locator("#sliceModalFileName")).to_contain_text("Repareret", timeout=25000)
    assert page.request.get(original).body() == raw
    print("Surface confirmation and verified copy OK")


def check_partition(page):
    """Split, save one editable project, release the parts and reopen it."""
    page.set_viewport_size(dict(width=1420,height=950))
    page.click('.quick-slice[data-file-id="1"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    ready = "#slicePreviewCanvas:not([aria-busy])"
    page.wait_for_selector(ready, timeout=25000)
    if page.is_visible("#lanLater"):
        page.click("#lanLater")
    original = page.request.get(urljoin(page.url,"/api/files/1/download")).body()
    page.click("#sliceToolCutBtn")
    expect(page.locator(".slice-stage-toolbar #cutCard")).to_be_visible()
    expect(page.locator(".slice-studio-sidebar")).to_be_hidden()
    page.select_option("#cutMode","plug")
    page.fill("#cutDepth","2")
    page.click("#sliceToolFitBtn")

    def hover(x, y, valid):
        # Adding a pin rebuilds the plane and can move the camera. Project
        # after that redraw so it cannot clear the new pointer event.
        point = page.evaluate("""async ([x,y])=>{
            await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
            const {stage,THREE:T,canvas,camera}=stageProbe, r=canvas.getBoundingClientRect();
            const p=stage.bounds().getCenter(new T.Vector3()).add(new T.Vector3(x,y,0)).project(camera);
            return [r.left+(p.x+1)*r.width/2,r.top+(1-p.y)*r.height/2];
        }""", [x,y])
        page.mouse.move(*point)
        expect(page.locator("#cutHint")).to_be_visible()
        expect(page.locator("#slicePreviewCanvas.cut-invalid")).to_have_count(0 if valid else 1)
        assert page.evaluate("""()=>stageProbe.modelGroup.children[0].material.emissive.r>0""") != valid
        return point

    page.mouse.click(*hover(11,0,False))
    expect(page.locator(".cut-pin")).to_have_count(0)
    page.mouse.click(*hover(0,0,True))
    expect(page.locator(".cut-pin")).to_have_count(1)
    hover(2,1,False)
    expect(page.locator("#cutHint")).to_contain_text("For tæt")
    hover(7,0,True)
    page.fill("#cutWall","2")
    expect(page.locator("#cutApply")).to_be_disabled()
    page.fill("#cutWall","1")
    # The initial surface inspection uses the same worker as Auto-plug.
    expect(page.locator("#checkSurface")).to_be_enabled(timeout=25000)
    with page.expect_response(lambda r:r.url.endswith("/cut")) as suggested:
        page.click("#cutAuto")
    assert suggested.value.ok, suggested.value.text()
    suggestion = suggested.value.json()["suggestion"]
    assert len(suggestion["pins"]) == 2
    expect(page.locator(".cut-pin")).to_have_count(2)
    expect(page.locator("#cutApply")).to_be_enabled()
    page.click("#sliceToolSplitBtn")
    expect(page.locator(".slice-stage-toolbar #splitCard")).to_be_visible()
    expect(page.locator(".slice-studio-sidebar")).to_be_hidden()
    expect(page.locator("#splitStatus")).to_contain_text("under 15 mm")
    expect(page.locator("#splitApply")).to_be_disabled()
    page.click("#sliceToolScaleBtn")
    expect(page.locator("#scaleMmZ")).to_have_value("8")
    page.fill("#scaleMmZ","1750")
    page.press("#scaleMmZ","Enter")
    expect(page.locator("#geoSX")).to_have_value("21875")
    expect(page.locator("#scaleMmY")).to_have_value("3937.5")
    page.fill("#geoSX","0.5")
    page.press("#geoSX","Tab")
    expect(page.locator("#scaleMmZ")).to_have_value("0.04")
    page.fill("#geoSX","12500")
    page.press("#geoSX","Tab")
    expect(page.locator("#scaleMmZ")).to_have_value("1000")
    page.uncheck("#geoLock")
    expect(page.locator("#scaleMmZ")).to_be_disabled()
    page.check("#geoLock")
    # A 960 x 720 x 320 mm box needs 320 parts and 639 preview nodes.
    # A short texture used to fail before the reviewed split could be applied.
    page.fill("#scaleMmZ", "320")
    page.press("#scaleMmZ", "Enter")
    expect(page.locator("#geoSZ")).to_have_value("4000")
    page.click("#sliceToolSplitBtn")
    for axis in "XYZ":
        page.fill("#split" + axis, "100")
    page.click("#splitAnalyze")
    expect(page.locator("#splitStatus")).to_contain_text("320 dele", timeout=60000)
    expect(page.locator("#splitStepCount")).to_contain_text("319 trin")
    expect(page.locator("#splitApply")).to_be_enabled()
    page.click("#sliceToolScaleBtn")
    page.fill("#scaleMmZ","16")
    page.press("#scaleMmZ","Enter")
    expect(page.locator("#geoSZ")).to_have_value("200")
    previews = []

    def observe(request):
        if request.method == "POST" and request.url.endswith("/cut") and request.post_data_json["action"] == "preview":
            previews.append(request.post_data_json["mode"])

    page.on("request",observe)
    page.click("#sliceToolSplitBtn")
    expect(page.locator("#splitMin")).to_be_visible()
    expect(page.locator("#splitPlugs")).to_be_checked()
    expect(page.locator("#splitCard")).not_to_contain_text("Faste tapper")
    expect(page.locator("#splitAnalyze")).to_be_enabled()
    page.clock.fast_forward(750)
    assert not previews
    page.fill("#splitX","12")
    expect(page.locator("#splitStatus")).to_contain_text("15 og 2000")
    expect(page.locator("#splitAnalyze")).to_be_disabled()
    expect(page.locator("#splitApply")).to_be_disabled()
    page.fill("#splitX","24")
    page.fill("#splitY","24")
    page.clock.fast_forward(750)
    expect(page.locator("#splitAnalyze")).to_be_enabled()
    expect(page.locator("#splitApply")).to_be_hidden()
    assert not previews
    page.click("#splitAnalyze")
    expect(page.locator("#splitStatus")).to_have_text("4 dele · 1 plade",timeout=25000)
    assert previews == ["dowel"]
    expect(page.locator("#splitAnalyze")).to_be_hidden()
    expect(page.locator("#splitStats")).to_contain_text("løse plugs")
    expect(page.locator("#splitStats")).not_to_contain_text("faste tapper")
    expect(page.locator("#splitEngrave")).to_be_checked()
    expect(page.locator("#splitGuide")).not_to_be_checked()
    # Display and document preferences leave the reviewed geometry intact.
    page.uncheck("#splitShow")
    page.check("#splitGuide")
    page.uncheck("#splitGuide")
    page.clock.fast_forward(750)
    expect(page.locator("#splitApply")).to_be_enabled()
    expect(page.locator("#splitAnalyze")).to_be_hidden()
    assert previews == ["dowel"]
    page.check("#splitShow")
    page.check("#splitGuide")
    page.click("#splitSteps summary")
    expect(page.locator("#stepPrev")).to_be_disabled()
    page.click("#stepNext")
    page.click("#stepNext")
    expect(page.locator("#stepNext")).to_be_disabled()
    expect(page.locator("#stepMatches span")).to_have_count(2)
    expect(page.locator("#stepMatches b.engraved")).to_have_text(["3", "4"])
    expect(page.locator("#stepMatches small")).to_have_count(2)
    expect(page.locator("#stepMatches")).to_contain_text("mm")
    page.click("#splitSteps summary")
    # The model is framed below the expanded toolbar. Hit its actual centre.
    point = page.evaluate("""async () => {
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        const {stage,THREE:T,canvas,camera}=stageProbe, r=canvas.getBoundingClientRect();
        const p=stage.bounds().getCenter(new T.Vector3()).project(camera);
        return [r.left+(p.x+1)*r.width/2,r.top+(1-p.y)*r.height/2];
    }""")
    page.mouse.move(*point)
    expect(page.locator("#splitHint")).to_contain_text("Plade 1")
    page.uncheck("#splitPlugs")
    expect(page.locator("#splitVisibility")).to_be_hidden()
    page.click("#splitConnectors summary")
    expect(page.locator("#splitWall")).to_be_visible()
    expect(page.locator("#splitClearance")).to_be_hidden()
    page.fill("#splitWall","10")
    expect(page.locator("#splitApply")).to_be_disabled()
    page.clock.fast_forward(750)
    assert previews == ["dowel"]
    page.click("#splitAnalyze")
    expect(page.locator("#splitStatus")).to_contain_text("læsbare samlenumre",timeout=25000)
    expect(page.locator("#splitApply")).to_be_disabled()
    expect(page.locator("#splitWarning")).to_be_hidden()
    page.uncheck("#splitEngrave")
    expect(page.locator("#splitConnectors")).to_be_hidden()
    page.click("#splitAnalyze")
    expect(page.locator("#splitApply")).to_be_enabled(timeout=25000)
    expect(page.locator("#splitStats")).to_be_empty()
    page.check("#splitPlugs")
    expect(page.locator("#splitVisibility")).to_be_visible()
    expect(page.locator("#splitClearance")).to_be_visible()
    page.click("#splitAnalyze")
    expect(page.locator("#splitWarning")).to_be_visible(timeout=25000)
    expect(page.locator("#splitMissing")).to_contain_text("løse plugs")
    page.set_viewport_size(dict(width=390, height=844))
    # Expanded settings and the warning must scroll above the action bar.
    page.click("#splitMissing")
    assert page.evaluate("""() => {
        const bounds = selector => document.querySelector(selector).getBoundingClientRect();
        return bounds('#splitScroll').bottom <= bounds('#splitCard .model-actions').top &&
               bounds('#splitApply').bottom <= bounds('#splitCard').bottom;
    }""")
    page.check("#splitAccept")
    expect(page.locator("#splitApply")).to_be_enabled()
    page.set_viewport_size(dict(width=1420,height=950))
    page.fill("#splitWall","1")
    page.check("#splitEngrave")
    page.click("#splitAnalyze")
    expect(page.locator("#splitStats")).to_contain_text("løse plugs",timeout=25000)
    expect(page.locator("#splitAccept")).not_to_be_checked()
    assert previews == ["dowel","none","none","dowel","dowel"]
    page.remove_listener("request",observe)
    with page.expect_response(lambda r:r.url.endswith("/cut")) as output:
        page.click("#splitApply")
    assert output.value.ok,output.value.text()
    assert output.value.status == 202
    expect(page.locator("#assemblyDownload")).to_be_visible(timeout=25000)
    job_url = output.value.url.removesuffix("/cut") + "/cut-jobs/" + output.value.json()["job_id"]
    published = page.request.get(job_url).json()
    assert published["state"] == "ready"
    assert len({item["draft"] for item in published["items"]}) == 6
    assert all(item["id"] == 1 for item in published["items"])
    plan = published["plan"]
    assert plan["mode"] == "dowel" and all(j["loose"] for j in plan["joints"])
    assert plan["count"] == 4 and len(plan["packs"]) == 2
    assert sum(pack["qty"] for pack in plan["packs"]) == len(plan["joints"])
    assert min(min(s) for s in plan["sizes"][:4]) >= 15
    assert len(plan["assembly"]["steps"]) == 3
    assert plan["assembly"]["engraved"] and all(pair["label"] for pair in plan["assembly"]["pairs"])
    assert published["guide"]["ext"] == ".pdf"
    with page.expect_download() as downloaded:
        page.click("#assemblyDownload")
    assert downloaded.value.path().read_bytes().startswith(b"%PDF-")
    assert output.value.request.post_data_json["signature"] == plan["signature"]
    expect(page.locator("#plateTree .tree-part")).to_have_count(6)
    expect(page.locator("#plateTree")).to_contain_text("Plugs 001")
    expect(page.locator("#plateTree")).to_contain_text("Plugs 002")
    page.wait_for_selector(ready)
    expect(page.locator("#cutDraftHint")).to_be_visible()
    page.click("#saveCutProject")
    expect(page.locator("#saveProjectName")).to_have_value("Test - Opdelt")
    expect(page.locator("#saveProjectFolder")).to_have_value(published["guide"]["folder_path"])
    with page.expect_response("**/api/slice/projects") as saved:
        page.click("#saveProjectConfirm")
    assert saved.value.status == 201, saved.value.text()
    item = saved.value.json()["item"]
    assert item["filename"] == "Test - Opdelt.3mf"
    page.click("#saveProjectDone")
    expect(page.locator("#cutDraftHint")).to_be_hidden()
    with page.expect_response("**/api/slice/drafts") as released:
        page.click("#sliceModalCloseBtn")
    assert released.value.ok and released.value.request.post_data_json["release"]
    assert page.request.get(urljoin(page.url, published["items"][0]["content_url"])).status == 409
    assert page.request.get(urljoin(page.url, published["guide"]["download_url"])).ok
    page.click(f'.quick-slice[data-file-id="{item["id"]}"]')
    page.wait_for_selector("#sliceSaveProject:enabled")
    page.wait_for_selector(ready)
    if page.is_visible("#lanLater"):
        page.click("#lanLater")
    expect(page.locator("#plateTree .tree-part")).to_have_count(6)
    expect(page.locator("#plateTree")).to_contain_text("Plugs 002")
    assert page.request.get(urljoin(page.url,"/api/files/1/download")).body() == original
    print("Adaptive split, optional PDF and six temporary objects reopened from one 3MF OK")


def check_workspace(page):
    """Keep actual cut parts, tool assignments and manual positions through a plate switch."""
    page.click("#sliceModalCloseBtn")
    page.click('.quick-slice[data-file-id="1"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    use_manual_profile(page)
    page.select_option("#slicePrinterSelect",label="Bambu Lab H3C")
    configure_nozzle(page, 1, "0.4", "Bambu PLA Basic @BBL H3C", "#808080")
    page.locator("#h3cAdvanced").evaluate("el => el.open = true")
    page.select_option("#diameter-solid_infill_filament","0.2")
    ready = "#slicePreviewCanvas:not([aria-busy])"
    page.wait_for_selector(ready)
    page.click("#sliceToolCutBtn")
    page.select_option("#cutMode","dowel")
    page.fill("#cutDiameter","2")
    page.fill("#cutDepth","2")
    page.click("#cutAdd")
    page.click("#cutAdd")
    page.locator("#cutPins input").first.fill("-4")
    with page.expect_response(lambda r:r.url.endswith("/cut")) as cut:
        page.click("#cutApply")
    assert cut.value.ok, cut.value.text()
    cut_files = cut.value.json()["items"]
    assert len(cut_files) == 3 and all(item.get("draft") and item["id"] == 1 for item in cut_files)
    expect(page.locator("#plateTree .tree-part")).to_have_count(4)
    expect(page.locator("#plateTree")).to_contain_text("Dyvel 2")
    page.wait_for_selector(ready)
    page.select_option("#movePartTo","new")
    page.wait_for_selector(ready)
    page.click("#allWorkPlates")
    expect(page.locator("#plateLabels span:visible")).to_have_count(2)
    page.locator("#workPlates .work-plate").first.click()
    page.wait_for_selector(ready)
    page.click('[data-workspace="setup"]')
    expect(page.locator("#diameter-solid_infill_filament")).to_have_value("0.2")
    with page.expect_response(lambda r:r.url.endswith("/slice")) as req:
        slice_plate(page)
    assert req.value.ok, req.value.text()
    parts = req.value.request.post_data_json["parts"]
    assert req.value.request.post_data_json["draft"] == cut_files[1]["draft"]
    assert [p["draft"] for p in parts] == [cut_files[2]["draft"]]*2
    assert len(parts)==2 and parts[0]["file_id"]==parts[1]["file_id"]
    assert parts[0]["geometry"]!=parts[1]["geometry"]
    expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=55000)
    page.click("#addWorkPlate")
    expect(page.locator("#emptyPlateLoad")).to_be_visible()
    page.click("#emptyPlateLoad")
    expect(page.locator("#slicePicker")).to_be_visible()
    for width in (320,1420):
        page.set_viewport_size(dict(width=width,height=820))
        assert_fit(page,["#slicePicker",".picker-layout"])
    source = page.request.get(urljoin(page.url,"/api/files/1/download")).body()
    file = {"name":"Cube Test.stl","mimeType":"model/stl","buffer":source}
    page.locator("#pickerInput").set_input_files(file)
    expect(page.locator("#sliceModalFileName")).to_have_text(file["name"],timeout=16000)
    page.wait_for_selector(ready)
    page.click("#sliceLoadModel")
    page.locator("#pickerList .picker-row:not(.folder)").filter(has_text="Cube Test.stl").first.click()
    page.click("#pickerOpen")
    expect(page.locator(".tree-plate.selected .tree-part")).to_have_count(2)
    page.wait_for_selector(ready)
    transfer=page.evaluate_handle("""data=>{
        const dt=new DataTransfer();
        dt.items.add(new File([new Uint8Array(data)],"Dropped.stl",{type:"model/stl"}));
        return dt;
    }""",list(source))
    for event in ("dragenter","dragover","drop"):
        page.dispatch_event("#slicePreviewCanvas",event,{"dataTransfer":transfer})
    transfer.dispose()
    expect(page.locator(".tree-plate.selected .tree-part")).to_have_count(3,timeout=16000)
    expect(page.locator(".tree-plate.selected")).to_contain_text("Dropped")
    page.wait_for_selector(ready)
    print("Cut, two dowels, mixed diameters, multiple plates, drop and both pickers OK")


def check_unsaved_cut_on_reload(page):
    """Leave the editor without using its close button or saving the cut."""
    page.click("#sliceModalCloseBtn")
    page.click('.quick-slice[data-file-id="1"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.wait_for_selector("#slicePreviewCanvas:not([aria-busy])")
    if page.is_visible("#lanLater"):
        page.click("#lanLater")
    page.click("#sliceToolCutBtn")
    page.select_option("#cutMode", "none")
    with page.expect_response(lambda r:r.url.endswith("/cut") and r.status!=202) as cut:
        page.click("#cutApply")
    assert cut.value.ok,cut.value.text()
    assert len(cut.value.request.post_data_json["workspace"])==32
    preview=urljoin(page.url,cut.value.json()["items"][0]["content_url"])
    expect(page.locator("#plateTree .tree-part")).to_have_count(2)
    assert page.request.get(preview).ok
    page.reload()
    for _ in range(50):
        if page.request.get(preview).status==409:
            break
        page.wait_for_timeout(100)
    else:
        raise AssertionError("The temporary cut survived pagehide")
    print("Reload released an unsaved cut and kept the original OK")


def wizard(page, serial, model, wrong=False):
    expect(page.locator("#lanModel")).to_be_hidden()
    expect(page.locator("#lanName")).to_be_hidden()
    page.click("#lanNext")
    expect(page.locator("#lanGuide")).to_be_visible()
    page.click("#lanNext")
    previous_size = page.viewport_size
    if wrong:
        # A compact mobile viewport with the lower area occupied by a keyboard.
        page.set_viewport_size(dict(width=320, height=365))
        assert_fit(page, ["#lanSetup", "#lanForm", "#lanSetup footer"])
    page.fill("#lanHost", "192.168.10.249")
    page.fill("#lanId", serial)
    page.fill("#lanCode", "00000000" if wrong else "12345678")
    expect(page.locator("#lanCode")).to_have_attribute("type","password")
    if wrong:
        page.locator("#lanCode").scroll_into_view_if_needed()
        expect(page.locator("#lanCode")).to_be_in_viewport()
        expect(page.locator("#lanNext")).to_be_in_viewport()
        page.click("#lanReveal")
        expect(page.locator("#lanCode")).to_have_attribute("type","text")
        page.set_viewport_size(previous_size)
        page.click("#lanBack")
        page.click("#lanNext")
        expect(page.locator("#lanCode")).to_have_attribute("type","password")
        expect(page.locator("#lanId")).to_have_value(serial)
        def unreachable(route):
            assert "code" not in route.request.post_data_json
            route.fulfill(json={"ok": False, "error": "Ingen kontakt."}, status=400)

        page.route("**/api/slice/lan/probe", unreachable, times=1)
        page.click("#lanNext")
        expect(page.locator("#lanStep")).to_have_text("Trin 4 af 6")
        expect(page.locator("#lanSetupTitle")).to_have_text("Kontakt")
        expect(page.locator("#lanChecks")).to_be_hidden()
        expect(page.locator("#lanNext")).to_have_text("Prøv igen")
        page.click("#lanNext")
        page.check("#lanVerified")
        page.click("#lanNext")
        expect(page.locator("#lanProblem")).to_contain_text("LAN-login")
        page.click("#lanBack")
        page.fill("#lanCode","12345678")
    page.click("#lanNext")
    expect(page.locator("#lanStep")).to_have_text("Trin 5 af 6")
    expect(page.locator("#lanChecks")).not_to_contain_text("Kontakt")
    expect(page.locator("#lanNext")).to_be_disabled()
    page.check("#lanVerified")
    page.click("#lanNext")
    expect(page.locator("#lanNext")).to_have_text("Næste")
    if serial == "READYTEST":
        expect(page.locator("#lanChecks")).to_contain_text("Kamera er valgfrit")
        with page.expect_response("**/api/slice/lan/test"):
            page.click("#lanRetry")
        expect(page.locator("#lanNext")).to_have_text("Næste")
        expect(page.locator("#lanRetry")).to_be_visible()
        expect(page.locator("#lanVerified")).to_be_checked()
    page.click("#lanNext")
    assert_fit(page,["#lanSetup","#lanForm"])
    expect(page.locator("#lanStep")).to_have_text("Trin 6 af 6")
    expect(page.locator("#lanSummary")).to_contain_text("Bambu Lab "+model)
    expect(page.locator("#lanName")).to_have_value("Bambu Lab "+model)
    page.click("#lanNext")
    expect(page.locator("#lanSetup")).to_be_hidden()
    expect(page.locator("#lanSerial")).to_have_value(serial)
    assert not page.input_value("#lanCode")
    assert page.evaluate("!JSON.stringify([localStorage,sessionStorage]).includes('12345678')")


def check_calibration_updates(page):
    # Simulate a firmware version change while the user is reviewing a
    # confirmed table. Do not silently change the open selection or save.
    def next_status(route):
        data = route.fetch().json()
        data["status"]["cali_version"] = "2"
        route.fulfill(json=data)

    def updated(route):
        data = route.fetch().json()
        changed, new = data["rows"]
        changed["value"] = .034
        new["name"] = "En anden profil"
        data.update(version="2", fingerprint="new-qa-reading")
        route.fulfill(json=data)

    page.route("**/api/slice/lan/status", next_status)
    page.route("**/api/slice/lan/calibrations", updated)
    try:
        # A manual refresh uses the same polling path as the six-second timer.
        page.locator("#lanRefresh").evaluate("b=>b.click()")
        expect(page.locator("#lanKNew")).to_be_visible(timeout=14000)
        expect(page.locator("#lanKRows")).not_to_contain_text("En anden profil")
        expect(page.locator("#lanKSave")).to_be_disabled()
        page.click("#lanKNew")
        expect(page.locator("#lanKTool")).to_have_value("1")
        page.select_option("#lanKTool","")
        expect(page.locator("#lanKRows")).to_contain_text("En anden profil")
        expect(page.locator("#lanKRows")).to_contain_text("Ændret fra")
        expect(page.locator("#lanKRows")).to_contain_text("Fjernet")
        expect(page.locator("#lanKRows")).to_contain_text("Ny")
        expect(page.locator("#lanKSave")).to_be_enabled()
        old=page.request.get(urljoin(page.url,"/api/slice/lan/history")).json()["groups"]
        assert len(old)==1 and old[0]["results"][0]["value"]!=.034
    finally:
        page.unroute("**/api/slice/lan/status", next_status)
        page.unroute("**/api/slice/lan/calibrations", updated)


def check_printer_alerts(page):
    """Simulate a finish and error without requesting real OS permissions."""
    page.evaluate("""() => {
        window.qaAlerts=[];
        Object.defineProperty(window,'Notification',{configurable:true,value:class {
            static get permission() {return 'granted'}
            constructor(title, options) {window.qaAlerts.push(options.body)}
        }});
    }""")
    state = "FINISH"
    def update_status(route):
        data = route.fetch().json()
        data["status"]["state"] = state
        route.fulfill(json=data)

    notify = page.locator('[data-field="notify"]')
    with page.expect_response("**/api/slice/lan/notify"):
        notify.check()
    expect(notify).to_be_enabled()
    page.route("**/api/slice/lan/status", update_status)
    try:
        page.click("#lanRefresh")
        expect(page.locator("#printerAlerts button").last).to_contain_text("Print færdigt")
        state = "FAILED"
        page.click("#lanRefresh")
        expect(page.locator("#printerAlerts button").last).to_contain_text("Tjek printeren")
        assert len(page.evaluate("window.qaAlerts")) == 2
    finally:
        page.unroute("**/api/slice/lan/status", update_status)
        page.locator("#printerAlerts").evaluate("e => e.replaceChildren()")
        with page.expect_response("**/api/slice/lan/notify"):
            notify.uncheck()
        expect(notify).to_be_enabled()


def check_printer_overview(page):
    """Same live device in the phone inspector and in the main navigation."""
    page.evaluate("window.qaPrinterPanel=document.getElementById('printerPanel')")
    expect(page.locator("#printerDock #printerPanel")).to_be_visible()
    expect(page.locator(".lan-device img")).to_be_visible()
    expect(page.locator(".lan-live [data-do=product]")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".lan-view")).to_be_hidden()
    assert not page.locator(".lan-view img").get_attribute("src")
    expect(page.locator(".lan-job progress")).to_have_js_property("value", 32)
    expect(page.locator('[data-field=layer]')).to_have_text("Lag 5 / 9")
    expect(page.locator('[data-field=eta]')).to_have_text("1 t 16 min tilbage")
    page.click("[data-do=job]")
    expect(page.locator("#lanDetail.lan-modal")).to_be_visible()
    expect(page.locator("#lanDetailBody")).to_contain_text("Testjob")
    page.click("#lanDetailDone")
    lamp = page.locator('.lan-tiles [role=switch]')
    expect(lamp).to_have_attribute("aria-checked","false")
    for mode, enabled in (("on", "true"), ("off", "false")):
        with page.expect_response("**/api/slice/lan/control") as command:
            lamp.click()
        assert command.value.ok and command.value.request.post_data_json["action"] == "light-" + mode
        expect(lamp).to_have_attribute("aria-checked", enabled)
    expect(page.locator(".lan-gauge")).to_have_count(4)
    expect(page.locator(".lan-product .lan-gauge")).to_have_count(2)
    expect(page.locator(".lan-controls .lan-gauge")).to_have_count(2)
    expect(page.locator(".lan-nozzle img:visible")).to_have_count(2)
    expect(page.locator(".lan-nozzle small")).to_have_text(["Venstre", "Højre"])
    expect(page.locator(".lan-nozzle b")).to_have_text(["0.4 mm", "0.4 mm"])
    expect(page.locator(".lan-gauge").first).to_contain_text("Venstre")
    expect(page.locator('.lan-gauge[data-symbol="heat"]')).to_contain_text("56°")
    expect(page.locator('.lan-gauge[data-symbol="chamber"]')).to_contain_text("31°")
    page.locator(".lan-gauge").first.click()
    expect(page.locator("#lanDetailBody")).to_contain_text("56° / 60°")
    expect(page.locator("#lanDetailBody")).to_contain_text("31° / 0°")
    page.click("#lanDetailClose")
    expect(page.locator(".lan-ams .lan-spool")).to_have_count(8)
    expect(page.locator(".lan-spool.no-roll")).to_have_count(5)
    expect(page.locator('.lan-spool[data-slot="0/0"] small')).to_have_text("74 %")
    expect(page.locator('.lan-spool[data-slot="0/0"] .lan-route')).to_contain_text("Højre")
    expect(page.locator('.lan-spool[data-slot="0/1"] .lan-route')).to_be_hidden()
    for w,h in ((320,568),(844,390),(390,844)):
        page.set_viewport_size(dict(width=w, height=h))
        assert_fit(page, ["#printer-workspace","#printerPanel","#lanStart",".lan-card",
                          ".lan-card .lan-head",".lan-hero",".lan-gauges",".lan-job",".lan-tiles",
                          ".lan-spools",".lan-options"])
        # Only the printer and camera area uses the darker slicer backdrop.
        panel_color = page.locator(".slice-studio-sidebar").evaluate("e => getComputedStyle(e).backgroundColor")
        expect(page.locator(".lan-monitor")).to_have_css("background-color", panel_color)
        expect(page.locator(".lan-unit").first).to_have_css("background-color", panel_color)
        expect(page.locator(".slice-studio-stage")).to_be_hidden()
    page.click('.lan-spool[data-slot="0/0"]')
    expect(page.locator("#lanDetailTitle")).to_contain_text("A1")
    expect(page.locator("#lanDetailBody")).to_contain_text("74 %")
    expect(page.locator("#lanDetailBody")).to_contain_text("#1177AA")
    assert_fit(page,["#lanDetail","#lanDetailBody","#lanDetail footer"])
    page.click("#lanDetailSetup")
    expect(page.locator("#setup-workspace")).to_be_visible()
    expect(page.locator(".slice-studio-stage")).to_be_visible()
    expect(page.locator('#spoolList [data-spool="0/0"]')).to_be_focused()
    page.click('[data-workspace="printer"]')
    page.click('[data-do="library"]')
    expect(page.locator("#filamentDialog")).to_be_visible()
    expect(page.locator("#materialImport")).to_be_enabled()
    page.click("#materialClose")


def check_printers(page):
    """The picker is driven by successful list results, independently of status."""
    # Moving the panel must leave the app's navigation, active colour and
    # slicer actions consistent with the neighbouring tabs.
    def css(selector, prop):
        return page.locator(selector).evaluate("(e,p) => getComputedStyle(e).getPropertyValue(p)", prop)

    page.click("#lanLater")
    tabs = css(".workspace-tabs", "background-color")
    active = css('.workspace-tabs [aria-selected="true"]', "color")
    footer = css(".slice-studio-footer", "background-color")
    page.click('[data-workspace="printer"]')
    expect(page.locator("#lanEmpty")).to_be_visible()
    expect(page.locator(".workspace-tabs")).to_have_css("background-color", tabs)
    expect(page.locator('[data-workspace="printer"]')).to_have_css("color", active)
    expect(page.locator(".slice-studio-footer")).to_have_css("background-color", footer)
    expect(page.locator("#printerPanel")).to_have_css("color-scheme", css("html", "color-scheme"))
    expect(page.locator("#lanAsk")).to_be_hidden()
    page.click("#lanConnect")
    expect(page.locator("#lanName")).to_be_hidden()
    page.click("#lanCancel")
    expect(page.locator("#lanAsk")).to_be_hidden()
    page.click("#sliceModalCloseBtn")
    def reopen():
        page.locator('[data-file-id="1"][data-action="open-info"]').click()
        page.click("#fileInfoSliceBtn")
    blocked = []
    page.route("**/api/slice/lan/list", lambda route: blocked.append(route))
    reopen()
    page.wait_for_selector("#printerLoad:visible")
    expect(page.locator("#lanAsk")).to_be_hidden()
    page.wait_for_timeout(250)
    blocked[0].fulfill(status=503, json={"ok":False,"error":"Test"})
    expect(page.locator("#printerLoad")).to_contain_text("ikke tilgængelig")
    expect(page.locator("#lanAsk")).to_be_hidden()
    page.unroute("**/api/slice/lan/list")
    page.click("#sliceModalCloseBtn")
    reopen()
    page.click("#lanNow")
    wizard(page,"TESTPRINTER","H2D",wrong=True)
    expect(page.locator(".lan-card .lan-indicator")).to_have_text("Online")
    check_printer_overview(page)
    page.click('[data-do="calibrations"]')
    expect(page.locator("#lanKRows>div")).to_have_count(2)
    page.select_option("#lanKTool","1")
    expect(page.locator("#lanKRows>div")).to_have_count(1)
    expect(page.locator("#lanKRows")).to_contain_text("Venstre")
    page.click("#lanKSave")
    expect(page.locator("#lanKStatus")).to_contain_text("Gemt")
    check_calibration_updates(page)
    page.click("#lanKClose")
    page.click('[data-do="stop"]')
    expect(page.locator("#lanConfirmText")).to_contain_text("Testjob")
    page.click("#lanDecline")
    page.click("#sliceModalCloseBtn")
    nav = css("#mobileBottomNav", "background-color")
    accent = css("#mobileBottomNav .active", "color")
    page.click('[data-mobile-action="printers"]')
    expect(page.locator("#mobileBottomNav")).to_have_css("background-color", nav)
    expect(page.locator('[data-mobile-action="printers"]')).to_have_css("color", accent)
    expect(page.locator("#newUploadsOverlay")).to_be_hidden()
    assert page.locator("#tab-printers #printerPanel").evaluate("node=>node===window.qaPrinterPanel")
    page.click('.lan-spool[data-slot="0/3"]')
    expect(page.locator("#lanDetailBody")).to_contain_text("Tom")
    expect(page.locator("#lanDetailSetup")).to_be_hidden()
    page.click("#lanDetailDone")
    page.click('[data-do="library"]')
    expect(page.locator("#filamentDialog")).to_be_visible()
    expect(page.locator("#materialImport")).to_be_enabled()
    page.click("#materialClose")
    hero = page.locator(".lan-hero")
    hero.scroll_into_view_if_needed()
    bounds = hero.bounding_box()
    x,y = bounds["x"]+bounds["width"]*.7, bounds["y"]+bounds["height"]*.4
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x-100, y)
    page.mouse.up()
    page.wait_for_selector(".lan-view img:visible")
    expect(page.locator('[data-do="camera"]')).to_have_attribute("aria-pressed","true")
    page.click('[data-do="product"]')
    expect(page.locator(".lan-view")).to_be_hidden()
    assert not page.locator(".lan-view img").get_attribute("src")
    page.click('[data-do="camera"]')
    page.wait_for_selector(".lan-view img:visible")
    expect(page.locator(".lan-view img")).to_have_js_property("naturalWidth", 96)
    # The simulated feed ends after three frames. It must reconnect while
    # fullscreen without needing to expose a camera URL to the browser.
    with page.expect_request("**/api/slice/lan/camera", timeout=10000):
        page.click('[data-do="full"]')
    expect(page.locator(".lan-full")).to_be_visible()
    expect(page.locator(".lan-full img")).to_have_js_property("naturalHeight", 54)
    page.click('[data-do="hide"]')
    expect(page.locator(".lan-view img")).to_be_hidden()
    assert not page.locator(".lan-view img").get_attribute("src")
    page.set_viewport_size(dict(width=1420,height=880))
    page.click(".lan-manage summary")
    check_printer_alerts(page)
    page.click('[data-do="retest"]')
    expect(page.locator("#lanChecks")).to_contain_text("2 værdier")
    page.click("#lanNext")
    page.click('[data-do="edit"]')
    page.click("#lanNext")
    page.click("#lanNext")
    assert not page.input_value("#lanCode") and not page.input_value("#lanHost")
    expect(page.locator("#lanId")).to_be_disabled()
    page.click("#lanNext")
    page.check("#lanVerified")
    page.click("#lanNext")
    expect(page.locator("#lanNext")).to_have_text("Næste")
    page.click("#lanNext")
    page.fill("#lanName","Værksted 2")
    page.click("#lanNext")
    expect(page.locator('.lan-card [data-field="name"]')).to_have_text("Værksted 2")
    page.click("#lanConnect")
    wizard(page,"RACKTEST","H3C")
    page.click("#lanConnect")
    wizard(page,"READYTEST","H3C")
    expect(page.locator(".lan-card .online")).to_have_count(3)
    expect(page.locator("[data-do=choose]:visible")).to_have_count(3)
    expect(page.locator(".lan-controls:visible")).to_have_count(0)
    page.click(".lan-card.selected [data-do=choose]")
    page.set_viewport_size(dict(width=320,height=660))
    expect(page.locator(".lan-card:visible")).to_have_count(1)
    expect(page.locator(".lan-card.selected .lan-job")).to_contain_text("Klar til print")
    rows = page.locator(".lan-card.selected .lan-spools")
    expect(rows).to_have_count(2)
    expect(rows.first.locator(".lan-slot")).to_have_text(["2","4","6","8"])
    expect(rows.last.locator(".lan-slot")).to_have_text(["1","3","5","7","9"])
    assert_fit(page, ["#lanCards",".lan-card.selected",".lan-card.selected .lan-unit"])
    page.select_option("#lanSerial", label="Alle printere")
    expect(page.locator(".lan-card:visible")).to_have_count(3)
    assert_fit(page, [".lan-card .lan-head",".lan-card .lan-indicator"])
    expect(page.locator(".lan-card .lan-indicator").first).to_have_css("white-space","nowrap")
    with page.expect_response("**/api/slice/lan/list"):
        page.click("#lanRefresh")
    expect(page.locator(".lan-card:visible")).to_have_count(3)
    page.click(".lan-card.selected [data-do=choose]")
    expect(page.locator(".lan-card:visible")).to_have_count(1)
    expect(page.locator("#lanSerial")).to_have_value("READYTEST")
    page.select_option("#lanSerial","TESTPRINTER")
    expect(page.locator(".lan-card:visible [data-field=name]")).to_have_text("Værksted 2")
    expect(page.locator("#lanStart")).to_be_in_viewport()
    page.select_option("#lanSerial","READYTEST")
    page.set_viewport_size(dict(width=1420,height=880))
    expect(page.locator(".lan-card:visible")).to_have_count(1)
    page.click("#lanAll")
    expect(page.locator(".lan-card:visible")).to_have_count(3)
    def offline(route):
        if route.request.post_data_json["serial"]=="READYTEST":
            route.fulfill(status=502,json=dict(ok=False, error="Test offline"))
        else:
            route.continue_()
    page.route("**/api/slice/lan/status", offline)
    page.click("#lanRefresh")
    expect(page.locator(".lan-card .offline")).to_have_count(1)
    expect(page.locator(".lan-card.selected [data-do=light]")).to_be_disabled()
    expect(page.locator(".lan-card .online")).to_have_count(2)
    expect(page.locator("#lanSerial")).to_have_value("READYTEST")
    assert_fit(page,["#printerPanel","#lanCards"])
    page.click(".lan-card.selected [data-do=choose]")
    # Selecting a dashboard printer must also choose its physical device and matching profile.
    page.click(".lan-card.selected [data-do=slice]")
    page.locator("#pickerList .picker-row").filter(has_text="Test.stl").first.click()
    page.click("#pickerOpen")
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    expect(page.locator("#spoolPrinter")).to_have_value("READYTEST")
    expect(page.locator("#slicePrinterSelect")).to_be_disabled()
    expect(page.locator("#slicePrinterSelect option:checked")).to_have_text("Bambu Lab H3C")
    page.click('[data-workspace="printer"]')
    page.select_option("#lanSerial","TESTPRINTER")
    page.click(".lan-card.selected [data-do=slice]")
    expect(page.locator("#spoolPrinter")).to_have_value("TESTPRINTER")
    expect(page.locator("#slicePrinterSelect option:checked")).to_have_text("Bambu Lab H2D")
    expect(page.locator("#sliceModalFileName")).to_have_text("Test.stl")
    page.select_option("#spoolPrinter","READYTEST")
    expect(page.locator("#slicePrinterSelect")).to_be_disabled()
    expect(page.locator("#slicePrinterSelect option:checked")).to_have_text("Bambu Lab H3C")
    page.click("#sliceModalCloseBtn")
    expect(page.locator("#tab-printers")).to_be_visible()
    page.click('[data-tab="files"]')
    page.set_viewport_size(dict(width=390, height=844))
    reopen()
    page.click('[data-workspace="printer"]')
    expect(page.locator("#lanSerial")).to_have_value("READYTEST")
    expect(page.locator(".lan-card:visible .offline")).to_be_visible()
    expect(page.locator('#lanSerial option[value=""]')).to_have_count(0)
    expect(page.locator("#lanAsk")).to_be_hidden()
    page.unroute("**/api/slice/lan/status")
    page.click('[data-workspace="setup"]')
    print("Shared mobile dashboard, spool details, swipe, camera, alerts and Flow Dynamics OK")


def verify(url, login):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("BROWSER_CHANNEL") or None,
                                     args=["--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport=dict(width=1520, height=950))
        page.set_default_timeout(25000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(
            (url + "/", "blob:" + url + "/")) else route.abort())
        # Give an existing Studio profile a deterministic colour, independent of the installed bundle.
        black_profile = "Bambu TPU 75A(2.85mm) @BBL H3C"

        def studio_colour(route):
            response = route.fetch()
            payload = response.json()
            payload["profiles"]["filament_info"][black_profile]["color"] = "#000000"
            route.fulfill(response=response, json=payload)

        page.route(url + "/api/slice/profiles", studio_colour)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text) if "Multiple instances of Three.js" in msg.text else None)
        page.add_init_script("""window.policyViolations = [];
            document.addEventListener("securitypolicyviolation", event => {
                window.policyViolations.push([event.effectiveDirective, event.blockedURI]);
            });""")
        page.on("dialog", lambda d: d.accept("QA") if d.type=="prompt" else d.accept())
        page.clock.install()
        requests = []
        page.on("request", lambda r: requests.append(urlsplit(r.url)))
        page.goto(url + "/" + login)
        page.locator("#appOnboardingDoneBtn").wait_for()
        onboarding(page)
        assert not any("recent=1" in req.query for req in requests if req.path == "/api/files")
        check_library_previews(page)
        page.click("#recentFilesToggle")
        expect(page.locator("#filesCaption")).to_have_text("Seneste filer")
        page.click("#recentFilesToggle")
        expect(page.locator("#fileGrid .file-card")).to_have_count(0)
        check_app_icons(page)
        check_layer_toolpaths(page)
        page.set_viewport_size(dict(width=1520, height=950))
        page.click('[data-tab="settings"]')
        page.click('[data-settings-tab="slicer"]')
        page.click("#settingsFilaments")
        expect(page.locator("#materialOwnCount")).to_have_text("0")
        expect(page.locator("#materialStockCount")).to_have_text("2247")
        expect(page.locator("#materialImport")).to_be_enabled()
        beds = page.request.get(url + "/api/slicer/plates").json()["items"]
        supported = {model:bed["name"] for bed in beds for model in bed.get("models", [])}
        assert len(supported) == 16 and supported["Bambu Lab H3C"] == "bbl-3dp-H3C.stl"
        assert supported["Bambu Lab H2S"] == "bbl-3dp-O1S.stl"
        for bed in beds:
            response = page.request.get(urljoin(url,bed["url"]))
            assert response.ok and len(response.body()) == bed["size"]
        assert page.request.get(url+"/api/slicer/plates/bbl-3dp-hotend.stl").status==404
        page.click("#materialClose")
        page.click('[data-tab="files"]')
        page.keyboard.press("Control+k")
        expect(page.locator("#mapperSearchInput")).to_be_focused()
        page.keyboard.press("Escape")
        page.locator(".folder-tile-name").first.click()
        page.select_option("#librarySort","name")
        page.click('[data-library-view="list"]')
        expect(page.locator("#fileGrid")).to_have_class("file-grid library-list")
        page.click('[data-library-view="grid"]')
        check_model_viewer(page)
        expect(page.locator('#sidebarNav [data-tab="printers"] + #openSlicerPicker')).to_be_visible()
        expect(page.locator('.mapper-current-actions #openSlicerPicker')).to_have_count(0)
        page.click("#openSlicerPicker")
        expect(page.locator("#slicePicker")).to_be_visible()
        page.click("#pickerClose")
        page.set_viewport_size(dict(width=390, height=844))
        page.click('[data-mobile-action="navigate"]')
        page.click("#openSlicerPicker")
        expect(page.locator("#slicePicker")).to_be_visible()
        page.click("#pickerClose")
        page.locator('[data-file-id="1"][data-action="open-info"]').click()
        page.click("#fileInfoSliceBtn")
        check_printers(page)
        page.wait_for_selector("#sliceModalStartBtn:enabled")
        page.locator("#sliceModalFileName").evaluate("el => el.textContent = 'Long_project_name_'.repeat(8) + '.stl'")
        for w,h in ((320,700),(390,844),(844,390),(1024,768),(1520,950)):
            page.set_viewport_size(dict(width=w,height=h))
            assert_fit(page, ["#sliceModal",".slice-modal-card",".slice-studio-sidebar",".main"])
            for control in ("#sliceModalStartBtn", "#showProcess", '[data-workspace="printer"]'):
                expect(page.locator(control)).to_be_in_viewport(ratio=0.99)
            assert page.locator("#slicePreviewCanvas").bounding_box()["height"]>=135
        models = page.locator("#slicePrinterSelect option").all_text_contents()
        assert len(models) == len(set(models)) and not any("nozzle" in name for name in models)
        use_manual_profile(page)
        page.select_option("#slicePrinterSelect", label="Bambu Lab P1P")
        expect(page.locator("#sliceFilamentProfileSelect option:checked")).to_contain_text("P1P")
        page.select_option("#slicePrinterSelect", label="Bambu Lab A1")
        expect(page.locator("#sliceNozzleLeftFlowSelect")).to_be_disabled()
        page.select_option("#slicePrinterSelect", label="Bambu Lab H2D")
        expect(page.locator("#spoolPrinter")).to_have_value("")
        expect(page.locator("#h3cRoles")).to_be_hidden()
        page.select_option("#sliceNozzleRightDiameterSelect", "0.6")
        expect(page.locator("#nozzleFlowNote")).to_be_hidden()
        expect(page.locator('#sliceNozzleRightFlowSelect [value="high_flow"]')).to_be_enabled()
        page.select_option("#sliceNozzleRightFlowSelect", "high_flow")
        expect(page.locator("#sliceNozzleRightFlowSelect")).to_have_value("high_flow")
        page.select_option("#slicePrinterSelect", label="Bambu Lab H3C")
        # Manual profile selection persists across printer models. Reconnect
        # the simulated printer before testing its spool matching dialog.
        expect(page.locator("#spoolPrinter")).to_have_value("")
        page.select_option("#spoolPrinter", "READYTEST")
        expect(page.locator("#slicePrinterSelect")).to_be_disabled()
        expect(page.locator("#slicePrinterSelect option:checked")).to_have_text("Bambu Lab H3C")
        configure_nozzle(page, 1, "0.6")
        assert "0.6 nozzle" in page.input_value("#slicePrinterSelect")
        assert "0.6 nozzle" in page.input_value("#sliceProcessProfileSelect")
        assert "0.6 nozzle" in page.input_value("#sliceFilamentProfileSelect")
        configure_nozzle(page, 1, "0.4", "Bambu TPU 75A(2.85mm) @BBL H3C")
        expect(page.locator("#sliceNozzleLeftFlowSelect")).to_have_value("tpu285")
        expect(page.locator("#nozzleFlowNote")).to_contain_text("TPU285")
        configure_nozzle(page, 1, "0.4", "Bambu PLA Basic @BBL H3C", "#808080")
        expect(page.locator("#h3cRoles")).to_be_visible()
        if not page.locator("#h3cAdvanced").evaluate("el => el.open"):
            page.click("#h3cAdvanced summary")
        page.select_option("#diameter-solid_infill_filament","0.2")
        expect(page.locator("#profile-solid_infill_filament")).to_have_value("2")
        expect(page.locator("#plateRows input[type=color]")).to_have_value("#808080")
        assert all("0.2 nozzle" in name for name in page.locator(
            "#profile-solid_infill_filament option").evaluate_all("os=>os.map(o=>o.value)") if name!="2")
        expect(page.locator("#profile-sparse_infill_filament")).to_have_value("1")
        page.select_option("#diameter-support_filament","0.2")
        expect(page.locator("#profile-support_interface_filament")).to_have_value("2")
        expect(page.locator("#h3cSupportNotice")).to_be_visible()
        page.check("#h3cSupportEnabled")
        expect(page.locator("#h3cSupportNotice")).to_be_hidden()
        page.uncheck("#h3cSupportEnabled")
        page.select_option("#diameter-support_filament","")
        page.select_option("#diameter-solid_infill_filament","")
        expect(page.locator("#plateRows fieldset")).to_have_count(0)
        page.set_viewport_size(dict(width=390, height=844))
        private_presets(page)
        page.set_viewport_size(dict(width=1520, height=950))
        rack = page.locator("#nozzleRack button")
        expect(rack).to_have_count(9)
        expect(page.locator("#primaryMaterial")).to_be_hidden()
        rack.nth(1).click()
        page.select_option("#nozzleProfile", black_profile)
        expect(page.locator("#nozzleColor")).to_have_value("#000000")
        page.click("#nozzleSave")
        expect(rack.nth(1).locator(".material-dot")).to_have_css("background-color", "rgb(0, 0, 0)")
        rack.nth(1).click()
        page.fill("#nozzleColor", "#123abc")
        page.click("#nozzleSave")
        rack.nth(1).click()
        expect(page.locator("#nozzleColor")).to_have_value("#123abc")
        page.click("#nozzleRemove")
        rack.nth(4).click()
        expect(page.locator("#nozzleRemove")).to_be_hidden()
        page.click("#nozzleCancel")
        expect(rack.nth(4)).to_contain_text("+")
        configure_nozzle(page, 5, "0.6")
        expect(rack.nth(4)).to_contain_text("0.6 mm")
        rack.nth(4).click()
        page.select_option("#nozzleDiameter", "0.2")
        page.keyboard.press("Escape")
        expect(rack.nth(4)).to_contain_text("0.6 mm")
        configure_nozzle(page, 2, "0.8")
        expect(rack.nth(1)).to_contain_text("0.8 mm")
        rack.nth(1).click()
        page.click("#nozzleRemove")
        expect(rack.nth(1)).to_contain_text("+")
        expect(page.locator("#plateRows legend")).to_contain_text("0.6 mm")
        expect(page.locator("#slicePreviewFootprint")).to_contain_text("24 x 18", timeout=25000)
        rack.nth(4).click()
        page.select_option("#nozzleFlow", "high_flow")
        page.click("#nozzleSave")
        page.click('[data-workspace="process"]')
        page.click('[data-slice-process-tab="experimental"]')
        expect(page.locator("#sliceProcessSettingsList [data-slice-setting-key]")).to_have_count(3,timeout=25000)
        experimental = page.locator('[data-slice-setting-key="seam_placement_away_from_overhangs"]')
        help_button = page.locator('[data-process-help="seam_placement_away_from_overhangs"]')
        help_button.focus()
        expect(page.locator("#processHelpTip")).to_contain_text("bedre understøttet")
        page.keyboard.press("Escape")
        expect(page.locator("#processHelpTip")).to_be_hidden()
        before = experimental.is_checked()
        experimental.click()
        page.click('[data-slice-process-tab="registry"]')
        assert experimental.is_checked() != before
        experimental.click()
        expect(page.locator("#sliceProcessSettingsMeta")).to_contain_text("306/306", timeout=25000)
        process_search = page.locator("#sliceProcessSettingsSearchInput")
        expect(page.locator("[data-process-help]")).to_have_count(306)
        process_search.fill("laghøjde")
        expect(page.locator('[data-process-help="layer_height"]')).to_be_visible()
        process_search.fill("enable_support")
        expect(page.get_by_role("checkbox", name="Aktivér støtte", exact=True)).to_be_visible()
        process_search.fill("Top Z distance")
        expect(page.locator('[data-slice-setting-key="support_top_z_distance"]')).to_have_attribute("aria-label", "Øverste Z-afstand")
        process_search.clear()
        page.click('[data-workspace="setup"]')
        page.click("#profilesBox summary")
        page.click("#profileSave")
        expect(page.locator("#customProfile")).to_have_value("QA")
        rack.nth(4).click()
        page.click("#nozzleRemove")
        page.click("#profileLoad")
        expect(rack.nth(4)).to_contain_text("0.6 mm")
        expect(page.locator('[data-filament-flow="2"]')).to_have_value("high_flow")
        page.click("#sliceToolMoveBtn")
        expect(page.locator("#geoX")).to_be_focused()
        # H3C, 24 x 18 x 8 mm model. A full 5 mm clearance is allowed.
        warning = page.locator("#volumeWarning")
        page.fill("#geoZ", "312")
        expect(warning).to_be_hidden()
        page.fill("#geoZ", "313")
        expect(warning).to_contain_text("Mindre end 5 mm")
        expect(page.locator("#volumeHeight")).to_contain_text("320 mm")
        page.fill("#geoZ", "327")
        expect(warning).to_contain_text("Uden for byggevolumenet")
        page.fill("#geoX", "154")
        page.fill("#geoZ", "0")
        expect(page.locator("#volumeEdge")).to_be_visible()
        expect(page.locator("#volumeHeight")).to_be_hidden()
        page.fill("#geoX", "0")
        expect(warning).to_be_hidden()
        page.click("#sliceToolScaleBtn")
        expect(page.locator("#geoSX")).to_be_focused()
        page.click("#sliceToolMirrorBtn")
        expect(page.locator("#geoMX")).to_be_focused()
        page.click("#sliceToolFitBtn")
        page.click('[data-workspace="objects"]')
        page.click("#objectBox summary")
        page.click("#addObject")
        expect(page.locator("#objectList fieldset")).to_have_count(2)
        page.uncheck("#useObjects")
        page.click("#objectBox summary")
        page.click('[data-workspace="setup"]')
        page.click("#sliceToolPaintBtn")
        expect(page.locator("#setup-workspace [id^=paint]")).to_have_count(0)
        primary_color = page.locator("#plateFirstColor input").input_value()
        second_color = page.locator("#paintTint").input_value()
        page.locator("#paintTint").fill("#334455")
        expect(page.locator('#plateRows input[type="color"]').first).to_have_value("#334455")
        page.locator("#paintPalette button").first.click()
        page.locator("#paintTint").fill("#112233")
        expect(page.locator('#plateFirstColor input')).to_have_value("#112233")
        page.locator("#paintTint").fill(primary_color)
        page.locator("#paintPalette button").nth(1).click()
        expect(page.locator("#paintTint")).to_have_value("#334455")
        page.locator("#paintTint").fill(second_color)
        page.select_option("#paintMode", "fill")
        page.click("#slicePreviewCanvas")
        expect(page.locator("#paintCount")).to_contain_text("12 malede")
        page.click("#paintBack")
        page.select_option("#paintMode", "brush")
        page.click("#slicePreviewCanvas")
        page.click("#paintBack")
        page.select_option("#paintMode", "plane")
        page.click("#slicePreviewCanvas")
        expect(page.locator("#paintCount")).to_contain_text("2 malede")
        requests.clear()
        with page.expect_response(lambda r: r.url.endswith("/slice")) as result:
            slice_plate(page, match=True)
        picked = result.value.request.post_data_json["filament_match"]
        assert picked["serial"] == "READYTEST"
        assert picked["choices"] == [dict(key="32/0",position=16),dict(key="32/1",position=17)]
        assert result.value.ok, result.value.text()
        expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=45000)
        assert not any(req.path in {"/api/files", "/api/files/search", "/api/slice/status"} for req in requests)
        assert any(req.path == "/api/files/1/slice-result" for req in requests)
        expect(page.locator("#sliceResultFileMeta")).to_contain_text(" lag")
        page.click("#resultLan")
        with page.expect_response(lambda r:r.url.endswith("/lan/plan")) as plan:
            page.select_option("#lanTarget", "RACKTEST")
        assert plan.value.ok, plan.value.text()
        expect(page.locator("#lanMapping select")).to_have_count(2)
        expect(page.locator("#lanSend")).to_be_disabled()
        with page.expect_response(lambda r:r.url.endswith("/lan/plan")) as plan:
            page.select_option("#lanTarget","READYTEST")
        assert plan.value.ok, plan.value.text()
        page.set_viewport_size(dict(width=320,height=660))
        assert_fit(page,["#lanPrint","#lanMapping","#lanPrint footer"])
        choices = page.locator("#lanMapping select")
        expect(choices.first).to_have_value("32,0")
        expect(choices.last).to_have_value("32,1")
        choices.first.select_option("32,0")
        choices.last.select_option("32,1")
        expect(page.locator("#lanSend")).to_be_disabled()
        page.check("#lanEmptyBed")
        expect(page.locator("#lanSend")).to_be_disabled()
        page.check("#lanApprove")
        with page.expect_response(lambda r:r.url.endswith("/lan/print")) as job:
            page.click("#lanSend")
        assert job.value.ok, job.value.text()
        replay = page.request.post(url+"/api/slice/lan/print", data=job.value.request.post_data_json,
                                   headers={"Origin":url,"X-Fjord3D-LAN":"1"})
        assert replay.status == 400
        expect(page.locator('.lan-card:visible [data-field="feedback"]')).to_contain_text("accepterede")
        expect(page.locator("#printerDock #openLayers")).to_be_visible()
        expect(page.locator("#printerDock #resultLan")).to_be_visible()
        # The whole action may move to another row on a narrow phone.
        expect(page.locator("#printerDock #resultLan")).to_have_css("white-space","nowrap")
        assert_fit(page, ["#lanNotices",".slice-result-actions","#openLayers","#resultLan"])
        page.set_viewport_size(dict(width=390, height=844))
        assert_fit(page, ["#sliceModal",".main"])
        page.click("#openLayers")
        expect(page.locator("#layerScene")).to_be_visible(timeout=15000)
        expect(page.locator("#layer3d")).to_be_checked()
        last=page.locator("#layerRange").get_attribute("max")
        assert int(last)>5 and page.input_value("#layerRange")==last
        filament_legend = page.inner_text("#layerLegend")
        expect(page.locator("#layerTitle")).to_contain_text(f"Lag {last} / {last}")
        page.locator("#layerRange").evaluate("e=>{e.value=5;e.dispatchEvent(new Event('input'))}")
        expect(page.locator("#layerTitle")).to_contain_text("Lag 5 /")
        assert filament_legend and page.inner_text("#layerLegend") == filament_legend
        page.check("#layer3d")
        expect(page.locator("#layerScene")).to_be_visible()
        page.click("#layerPlay")
        expect(page.locator("#layerTitle")).to_contain_text("Lag 7 /")
        page.click("#layerPlay")
        page.click("#layerReset")
        page.select_option("#layerScheme","feature")
        # A prime-only layer must still list every feature used on the plate.
        page.locator("#layerRange").evaluate("e=>{e.value=1;e.dispatchEvent(new Event('input'))}")
        expect(page.locator("#layerLegend")).to_contain_text("wall",ignore_case=True)
        feature_legend = page.inner_text("#layerLegend")
        page.locator("#layerRange").evaluate("e=>{e.value=2;e.dispatchEvent(new Event('input'))}")
        expect(page.locator("#layerLegend")).to_contain_text("wall",ignore_case=True)
        assert page.inner_text("#layerLegend") == feature_legend
        page.select_option("#layerScheme","speed")
        expect(page.locator("#layerSpeedKey")).to_be_visible()
        expect(page.locator("#layerSpeedReading")).to_contain_text("mm/s")
        ticks = page.inner_text("#layerSpeedTicks")
        page.check("#layerAcceleration")
        page.uncheck("#layer3d")
        page.locator("#layerRange").evaluate("e=>{e.value=3;e.dispatchEvent(new Event('input'))}")
        assert page.inner_text("#layerSpeedTicks") == ticks
        page.check("#layer3d")
        page.select_option("#layerScheme","feature")
        expect(page.locator("#layerSpeedKey")).to_be_hidden()
        page.check("#showMoves")
        for w,h in ((320,700),(390,844),(844,390),(1024,768),(1440,900)):
            page.set_viewport_size(dict(width=w,height=h))
            assert_fit(page, ["#layerDialog",".layer-panel"])
            expect(page.locator("#layerLegend")).to_be_in_viewport()
            expect(page.locator("#layerReset")).to_be_in_viewport()
        page.click("#closeLayers")
        expect(page.locator("#sliceResultBox #openLayers")).to_be_visible()
        print(len(models), "models,", page.inner_text("#layerTitle"))
        page.click("#sliceModalCloseBtn")
        expect(page.locator("#fileInfoBackdrop")).to_be_hidden()
        page.set_viewport_size(dict(width=1400, height=920))
        page.click('.quick-slice[data-file-id="2"]')
        page.wait_for_selector("#sliceModalStartBtn:enabled")
        expect(page.locator("#sourcePlate option")).to_have_count(2)
        expect(page.locator("#slicePreviewFootprint")).to_contain_text("16 x 12")
        page.select_option("#sourcePlate", "2")
        expect(page.locator("#slicePreviewFootprint")).to_contain_text("32 x 12")
        page.click("#importProject")
        expect(page.locator("#sliceModalStatus")).to_contain_text("Profil indlæst")
        expect(page.locator("#plateMode")).to_have_value("roles")
        expect(page.locator("#profile-sparse_infill_filament")).to_have_value("2")
        expect(page.locator("#plateFirstColor input")).to_have_value("#118822")
        expect(rack.nth(1)).to_contain_text("0.6 mm")
        expect(page.locator('[data-filament-flow="2"]')).to_have_value("high_flow")
        with page.expect_response(lambda r: r.url.endswith("/slice")) as second:
            slice_plate(page)
        assert second.value.ok, second.value.text()
        assert second.value.request.post_data_json["source_plate"] == 2
        expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=45000)
        print("Two plates, role assignments and mixed flows OK")
        check_workspace(page)
        for width, touch in ((1420,False),(390,True)):
            page.click("#sliceModalCloseBtn")
            page.set_viewport_size(dict(width=width,height=844))
            check_stage(page,touch,run_slice=touch)
        page.click("#sliceModalCloseBtn")
        check_partition(page)
        page.click("#sliceModalCloseBtn")
        check_repair(page)
        page.click("#sliceModalCloseBtn")
        check_ring(page)
        page.click("#sliceModalCloseBtn")
        check_painted_project(page)
        page.click("#sliceModalCloseBtn")
        check_nozzle_regions(page)
        check_profile_nozzle_regions(page)
        page.click("#sliceModalCloseBtn")
        check_makerworld(page)
        violations = page.evaluate("window.policyViolations")
        assert violations == [], violations
        check_unsaved_cut_on_reload(page)
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    login = secrets.token_hex(32)
    image = sys.argv[1] if len(sys.argv) > 1 else "fjord3d:regression"
    container = subprocess.check_output([
        "docker", "run", "--rm", "-d", "-p", "127.0.0.1::8080", "-e", "QA_LOGIN=" + login,
        image, "python", "-c", SERVER
    ], text=True).strip()
    try:
        address = subprocess.check_output(["docker", "port", container, "8080/tcp"], text=True).strip()
        url = "http://" + address
        for _ in range(60):
            try:
                with urllib.request.urlopen(url + "/api/health", timeout=2):
                    break
            except OSError:
                time.sleep(.5)
        verify(url, login)
    finally:
        subprocess.run(["docker", "stop", "-t", "1", container], check=True)
