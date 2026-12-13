"""Run with Playwright and a local Docker image. Uses an ephemeral test database."""
import os
import secrets
import subprocess
import sys
import time
import urllib.request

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
app.upsert_file_record(folder, source.name, source, user.username, None)

@app.app.get('/' + os.environ.pop('QA_LOGIN'))
def qa_login():
    app.login_user(user)
    return app.redirect('/')

app.app.run(host='0.0.0.0', port=8080)
"""


def verify(url, login):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("BROWSER_CHANNEL") or None,
                                     args=["--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport=dict(width=1520, height=950))
        page.set_default_timeout(25000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url + "/" + login)
        # The introductory animation is independent of the slicer.
        page.locator("#appOnboardingDoneBtn").wait_for()
        page.locator('[id*="Onboarding"]').evaluate_all("els=>els.forEach(e=>e.classList.add('hidden'))")
        page.locator(".folder-tile-name").first.click()
        page.locator('[data-file-id="1"][data-action="open-info"]').click()
        page.click("#fileInfoSliceBtn")
        page.wait_for_selector("#sliceModalStartBtn:enabled")
        models = page.locator("#slicePrinterSelect option").all_text_contents()
        assert len(models) == len(set(models)) and not any("nozzle" in name for name in models)
        page.select_option("#slicePrinterSelect", label="Bambu Lab P1P")
        expect(page.locator("#sliceFilamentProfileSelect option:checked")).to_contain_text("P1P")
        page.select_option("#slicePrinterSelect", label="Bambu Lab A1")
        expect(page.locator("#sliceNozzleLeftFlowSelect")).to_be_disabled()
        page.select_option("#slicePrinterSelect", label="Bambu Lab H2D")
        page.select_option("#sliceNozzleRightDiameterSelect", "0.6")
        expect(page.locator("#nozzleFlowNote")).to_be_visible()
        expect(page.locator('#sliceNozzleRightFlowSelect [value="high_flow"]')).to_be_disabled()
        page.select_option("#slicePrinterSelect", label="Bambu Lab H3C")
        page.select_option("#sliceNozzleLeftDiameterSelect", "0.6")
        assert "0.6 nozzle" in page.input_value("#slicePrinterSelect")
        assert "0.6 nozzle" in page.input_value("#sliceProcessProfileSelect")
        assert "0.6 nozzle" in page.input_value("#sliceFilamentProfileSelect")
        page.select_option("#sliceNozzleLeftDiameterSelect", "0.4")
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
        page.click('[data-slice-process-tab="registry"]')
        expect(page.locator("#sliceProcessSettingsMeta")).to_contain_text("306/306", timeout=25000)
        page.click("#profilesBox summary")
        page.on("dialog", lambda d: d.accept("QA") if d.type=="prompt" else d.accept())
        page.click("#profileSave")
        expect(page.locator("#customProfile")).to_have_value("QA")
        rack.first.select_option("")
        page.click("#profileLoad")
        expect(rack.first).to_have_value("0.6")
        expect(page.locator('[data-filament-flow="2"]')).to_have_value("high_flow")
        page.click("#objectBox summary")
        page.click("#addObject")
        expect(page.locator("#objectList fieldset")).to_have_count(2)
        page.uncheck("#useObjects")
        page.click("#objectBox summary")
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
        with page.expect_response(lambda r: r.url.endswith("/slice")) as result:
            page.click("#sliceModalStartBtn")
        assert result.value.ok, result.value.text()
        expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=45000)
        page.click("#lanBox > summary")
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
        page.click("#closeLayers")
        print(len(models), "models,", page.inner_text("#layerTitle"))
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
