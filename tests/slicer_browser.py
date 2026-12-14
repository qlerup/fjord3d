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
bambu_lan.certificates = lambda host: {"8883":"test", "990":"test"}
def simulate(p, command=None):
    if command:
        assert command["ams_mapping"] == [0,1] and command["command"]=="project_file"
        return dict(accepted=True)
    return dict(state="IDLE" if p["serial"]=="READYTEST" else "RUNNING", slots=[
        dict(material="PLA",unit=0,slot=i,color="#000000",code="") for i in range(2)
    ], error=0, progress=32, layer=5, layers=9)
bambu_lan.exchange = simulate
bambu_lan.upload = lambda *args: None
app._ensure_storage_dirs()
app.init_db()
uid = app.create_user('materials', secrets.token_hex(18), 'admin')
user = app.load_user(str(uid))
folder = app.ensure_user_storage_ready(user)
source = app.folder_abs_path(folder)[1] / 'Test.stl'
trimesh.creation.box(extents=[24,18,8]).export(source)
row = app.upsert_file_record(folder, source.name, source, "uploader", None)
app._set_file_thumbnail_state(row["id"], "ready", app._generate_thumbnail_file(row, detailed=True))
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


def private_presets(page):
    import json
    page.click("#editFilaments")
    expect(page.locator("#materialName")).to_contain_text("Bambu PLA Basic")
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
    page.select_option("#sliceFilamentProfileSelect","Bambu PLA Basic @BBL H3C")
    page.select_option("#sliceNozzleLeftDiameterSelect","0.6")
    expect(page.locator("#sliceFilamentProfileSelect option", has_text="QA - Green")).to_have_count(0)
    page.select_option("#sliceNozzleLeftDiameterSelect","0.4")
    expect(page.locator("#sliceFilamentProfileSelect option", has_text="QA - Green")).to_have_count(1)


def check_layer_toolpaths(page):
    # Exercise the actual browser worker with variable dimensions and travel.
    program = """; filament_colour = #112233;#778899
G90
M83
; CHANGE_LAYER
; Z_HEIGHT: 0.18
; LAYER_HEIGHT: 0.18
; FEATURE: Inner wall
; LINE_WIDTH: 0.48
G1 X20 Y0 E1
; LINE_WIDTH: 0.51
G1 X20 Y20 E1
G1 X0 Y20
T1
; CHANGE_LAYER
; LAYER_HEIGHT: 0.24
; FEATURE: Outer wall
G2 X20 Y20 I10 J0 E2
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
    assert result["stride"] == 8
    assert result["colors"] == ["#112233", "#778899"]
    assert first["z"] == 0.18 and second["z"] == 0.42
    assert len(first["paths"]) == 24
    assert [round(first["paths"][i], 2) for i in (6, 7, 14, 15)] == [0.48, 0.18, 0.51, 0.18]
    assert first["paths"][-3:] == [0, 0, 0]
    assert second["paths"][-6:-3] == [20, 20, 1]
    assert len(second["paths"]) > 8 and result["maxX"] == 20
    assert result["segments"] == len(second["paths"]) // 8 + 3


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


def check_workspace(page):
    """Keep actual cut parts, tool assignments and manual positions through a plate switch."""
    page.click("#sliceModalCloseBtn")
    page.click('.quick-slice[data-file-id="1"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.select_option("#slicePrinterSelect",label="Bambu Lab H3C")
    page.select_option("#sliceNozzleLeftDiameterSelect","0.4")
    page.select_option("#sliceFilamentProfileSelect","Bambu PLA Basic @BBL H3C")
    page.fill("#plateFirstColor input","#808080")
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
    expect(page.locator("#plateTree .tree-part")).to_have_count(4)
    expect(page.locator("#plateTree")).to_contain_text("Dyvel 2")
    page.wait_for_selector(ready)
    page.select_option("#movePartTo","new")
    page.wait_for_selector(ready)
    page.click("#allWorkPlates")
    expect(page.locator("#overviewStatus")).to_contain_text("Klik")
    expect(page.locator("#overviewList button")).to_have_count(2)
    page.locator("#overviewList button").first.click()
    page.wait_for_selector(ready)
    page.click('[data-workspace="setup"]')
    expect(page.locator("#diameter-solid_infill_filament")).to_have_value("0.2")
    with page.expect_response(lambda r:r.url.endswith("/slice")) as req:
        page.click("#sliceModalStartBtn")
    assert req.value.ok, req.value.text()
    parts = req.value.request.post_data_json["parts"]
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


def verify(url, login):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("BROWSER_CHANNEL") or None,
                                     args=["--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport=dict(width=1520, height=950))
        page.set_default_timeout(25000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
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
        page.set_viewport_size(dict(width=390, height=844))
        page.locator('[data-file-id="1"][data-action="open-info"]').click()
        page.click("#fileInfoSliceBtn")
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
        page.select_option("#slicePrinterSelect", label="Bambu Lab P1P")
        expect(page.locator("#sliceFilamentProfileSelect option:checked")).to_contain_text("P1P")
        page.select_option("#slicePrinterSelect", label="Bambu Lab A1")
        expect(page.locator("#sliceNozzleLeftFlowSelect")).to_be_disabled()
        page.select_option("#slicePrinterSelect", label="Bambu Lab H2D")
        expect(page.locator("#h3cRoles")).to_be_hidden()
        page.select_option("#sliceNozzleRightDiameterSelect", "0.6")
        expect(page.locator("#nozzleFlowNote")).to_be_hidden()
        expect(page.locator('#sliceNozzleRightFlowSelect [value="high_flow"]')).to_be_enabled()
        page.select_option("#sliceNozzleRightFlowSelect", "high_flow")
        expect(page.locator("#sliceNozzleRightFlowSelect")).to_have_value("high_flow")
        page.select_option("#slicePrinterSelect", label="Bambu Lab H3C")
        page.select_option("#sliceNozzleLeftDiameterSelect", "0.6")
        assert "0.6 nozzle" in page.input_value("#slicePrinterSelect")
        assert "0.6 nozzle" in page.input_value("#sliceProcessProfileSelect")
        assert "0.6 nozzle" in page.input_value("#sliceFilamentProfileSelect")
        page.select_option("#sliceNozzleLeftDiameterSelect", "0.4")
        page.select_option("#sliceFilamentProfileSelect", "Bambu TPU 75A(2.85mm) @BBL H3C")
        expect(page.locator("#sliceNozzleLeftFlowSelect")).to_have_value("tpu285")
        expect(page.locator("#nozzleFlowNote")).to_contain_text("TPU285")
        page.select_option("#sliceFilamentProfileSelect", "Bambu PLA Basic @BBL H3C")
        expect(page.locator("#h3cRoles")).to_be_visible()
        page.fill("#plateFirstColor input","#808080")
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
        rack = page.locator("#nozzleRack select")
        expect(rack).to_have_count(8)
        expect(rack.first).to_be_visible()
        rack.first.select_option("0.6")
        rack.nth(1).select_option("0.8")
        expect(page.locator("#plateRows legend").nth(1)).to_contain_text("0.8 mm")
        rack.nth(1).select_option("")
        expect(page.locator("#plateRows legend")).to_contain_text("0.6 mm")
        expect(page.locator("#slicePreviewFootprint")).to_contain_text("24 x 18", timeout=25000)
        page.select_option('[data-filament-flow="2"]', "high_flow")
        page.click('[data-workspace="process"]')
        page.click('[data-slice-process-tab="registry"]')
        expect(page.locator("#sliceProcessSettingsMeta")).to_contain_text("306/306", timeout=25000)
        process_search = page.locator("#sliceProcessSettingsSearchInput")
        process_search.fill("enable_support")
        expect(page.get_by_role("checkbox", name="Enable support", exact=True)).to_be_visible()
        process_search.fill("Top Z distance")
        expect(page.locator('[data-slice-setting-key="support_top_z_distance"]')).to_have_attribute("aria-label", "Top Z distance")
        process_search.clear()
        page.click('[data-workspace="setup"]')
        page.click("#profilesBox summary")
        page.click("#profileSave")
        expect(page.locator("#customProfile")).to_have_value("QA")
        rack.first.select_option("")
        page.click("#profileLoad")
        expect(rack.first).to_have_value("0.6")
        expect(page.locator('[data-filament-flow="2"]')).to_have_value("high_flow")
        page.click("#sliceToolMoveBtn")
        expect(page.locator("#geoX")).to_be_focused()
        page.click("#sliceToolScaleBtn")
        expect(page.locator("#geoSX")).to_be_focused()
        page.click("#sliceToolMirrorBtn")
        expect(page.locator("#geoMX")).to_be_focused()
        page.click("#sliceToolFitBtn")
        page.click("#objectBox summary")
        page.click("#addObject")
        expect(page.locator("#objectList fieldset")).to_have_count(2)
        page.uncheck("#useObjects")
        page.click("#objectBox summary")
        page.click('[data-workspace="setup"]')
        page.select_option("#plateMode", "paint")
        page.select_option("#paintBrush", "fill")
        page.click("#slicePreviewCanvas")
        expect(page.locator("#paintCount")).to_contain_text("12 malede")
        page.click("#paintUndo")
        page.select_option("#paintBrush", "brush")
        page.click("#slicePreviewCanvas")
        page.click("#paintUndo")
        page.select_option("#paintBrush", "plane")
        page.click("#slicePreviewCanvas")
        expect(page.locator("#paintCount")).to_contain_text("2 malede")
        requests.clear()
        with page.expect_response(lambda r: r.url.endswith("/slice")) as result:
            page.click("#sliceModalStartBtn")
        assert result.value.ok, result.value.text()
        expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=45000)
        assert not any(req.path in {"/api/files", "/api/files/search", "/api/slice/status"} for req in requests)
        assert any(req.path == "/api/files/1/slice-result" for req in requests)
        expect(page.locator("#sliceResultFileMeta")).to_contain_text(" lag")
        page.click('[data-workspace="printer"]')
        page.click("#lanBox details summary")
        page.fill("#lanHost", "192.168.1.40")
        page.fill("#lanId", "TESTPRINTER")
        page.fill("#lanCode", "12345678")
        page.click("#lanPair")
        expect(page.locator("#lanStatus")).to_contain_text("RUNNING")
        with page.expect_response(lambda r: r.url.endswith("/lan/plan")) as plan:
            page.click("#lanPlan")
        assert plan.value.ok, plan.value.text()
        expect(page.locator("#lanMapping select")).to_have_count(2)
        expect(page.locator("#lanSend")).to_be_disabled()
        page.fill("#lanId","READYTEST")
        page.fill("#lanCode","12345678")
        page.click("#lanPair")
        expect(page.locator("#lanStatus")).to_contain_text("IDLE")
        page.click("#lanPlan")
        choices = page.locator("#lanMapping select")
        choices.first.select_option("[0,0]")
        choices.last.select_option("[0,1]")
        with page.expect_response(lambda r:r.url.endswith("/lan/print")) as job:
            page.click("#lanSend")
        assert job.value.ok, job.value.text()
        replay = page.request.post(url+"/api/slice/lan/print", data=job.value.request.post_data_json)
        assert replay.status == 400
        expect(page.locator("#lanMessage")).to_contain_text("accepterede")
        page.set_viewport_size(dict(width=390, height=844))
        assert_fit(page, ["#sliceModal",".main"])
        page.click("#openLayers")
        expect(page.locator("#layerTitle")).to_contain_text("Lag 1 /", timeout=15000)
        page.locator("#layerRange").evaluate("e=>{e.value=5;e.dispatchEvent(new Event('input'))}")
        expect(page.locator("#layerTitle")).to_contain_text("Lag 5 /")
        assert page.inner_text("#layerLegend")
        page.check("#layer3d")
        expect(page.locator("#layerScene")).to_be_visible()
        page.click("#layerPlay")
        expect(page.locator("#layerTitle")).to_contain_text("Lag 7 /")
        page.click("#layerPlay")
        page.click("#layerReset")
        page.select_option("#layerScheme","feature")
        # Mixed-diameter layers include passes that only prime a nozzle.
        # Move to the first model layer before checking the wall legend.
        page.locator("#layerRange").evaluate("e=>{e.value=2;e.dispatchEvent(new Event('input'))}")
        expect(page.locator("#layerLegend")).to_contain_text("wall",ignore_case=True)
        page.check("#showMoves")
        for w,h in ((320,700),(390,844),(844,390),(1024,768),(1440,900)):
            page.set_viewport_size(dict(width=w,height=h))
            assert_fit(page, ["#layerDialog",".layer-panel"])
            expect(page.locator("#layerLegend")).to_be_in_viewport()
            expect(page.locator("#layerReset")).to_be_in_viewport()
        page.click("#closeLayers")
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
        expect(rack.first).to_have_value("0.6")
        expect(page.locator('[data-filament-flow="2"]')).to_have_value("high_flow")
        with page.expect_response(lambda r: r.url.endswith("/slice")) as second:
            page.click("#sliceModalStartBtn")
        assert second.value.ok, second.value.text()
        assert second.value.request.post_data_json["source_plate"] == 2
        expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=45000)
        print("Two plates, role assignments and mixed flows OK")
        check_workspace(page)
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
