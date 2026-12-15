"""Headless Studio and Fjord3D in two disposable containers. Studio has no network."""
import secrets
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import expect, sync_playwright
from slicer_browser import SERVER, onboarding


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def check(page, url, login):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("dialog", lambda dialog: dialog.accept())
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())
    page.clock.install()
    page.goto(url + "/" + login)
    page.locator("#appOnboardingDoneBtn").wait_for()
    onboarding(page)
    page.set_viewport_size(dict(width=1480, height=960))
    page.locator(".folder-tile-name").first.click()
    page.click('.quick-slice[data-file-id="1"]')
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.select_option("#slicePrinterSelect", label="Bambu Lab H2D")
    page.wait_for_selector("#sliceModalStartBtn:enabled")
    page.click("#sliceModalStartBtn")
    page.click("#sliceNozzlePickLeftBtn")
    expect(page.locator("#sliceModalStatus")).to_contain_text("Slicing færdig", timeout=60000)
    page.click("#resultCloud")
    expect(page.locator("#studioSetup")).to_be_visible(timeout=30000)
    expect(page.locator("#studioConnect")).to_be_visible()
    # Do not request a real Bambu account or install anything in CI.
    page.click("#studioExpand")
    expect(page.locator("#studioConsole")).to_be_visible()
    expect(page.locator("#studioNotice")).to_be_hidden(timeout=30000)
    # The upper-right corner of the prepared preview has a green print
    # button. A project with editable objects would leave this control disabled.
    page.wait_for_function("""() => {
        const c = document.querySelector('#studioScreen').getContext('2d');
        const pixels = c.getImageData(1140, 30, 140, 40).data;
        let green = 0;
        for (let i=0; i<pixels.length; i+=4) {
            if (pixels[i+1]>110 && pixels[i+1]>pixels[i]*1.6 && pixels[i+1]>pixels[i+2]*1.2) green++;
        }
        return green>900;
    }""", timeout=45000)

    # A different browser under the same Fjord3D account cannot take over.
    other = page.context.browser.new_context()
    try:
        other.request.get(url + "/" + login)
        res = other.request.post(url + "/api/slice/studio/open", data={"file_id": 0},
                                 headers={"Origin": url, "X-Fjord3D-Cloud": "1"})
        assert res.status == 409, res.status
    finally:
        other.close()

    page.click("#studioRead")
    expect(page.locator("#studioInstructions")).to_contain_text("Manage Result", timeout=15000)
    page.click("#studioHide")
    page.click('[data-workspace="printer"]')
    page.click("#cloudOfficial")
    expect(page.locator("#studioNotice")).to_be_hidden(timeout=15000)
    page.set_viewport_size(dict(width=390, height=844))
    expect(page.locator("#studioScreen")).to_be_visible()

    # Supply a synthetic result only after verifying the real client rejects
    # a request outside the correct history dialog.
    sample = {"name": "Left_STD_Test", "filament": "Test PLA", "value": .025,
              "position": "", "flow": "Standard"}
    page.route("**/studio/calibrations", lambda r: r.fulfill(json={
        "ok": True, "side": "left", "diameter": "0.4", "results": [sample], "fingerprint": "test"}))
    page.click("#studioRead")
    expect(page.locator("#studioRows")).to_contain_text("K 0.025")
    expect(page.locator("#studioSide")).to_have_value("left")
    expect(page.locator("#studioDiameter")).to_have_value("0.4")
    page.click("#studioBack")
    # The normal workflow is a native read and review with the official
    # window hidden. Use fictional history, never a real account or printer.
    page.click("#studioHide")
    expect(page.locator("#studioConsole")).to_be_hidden()
    page.click("#cloudRead")
    expect(page.locator("#cloudSessionNote")).to_contain_text("Forbind Bambu")
    expect(page.locator("#studioConsole")).to_be_hidden()
    reads, saves = [], []
    source = {"side": "right", "diameter": "0.4", "printer": "Unit 2"}
    old = dict(sample, value=.012)
    gone = dict(sample, name="Removed")
    new = dict(sample, name="New item", value=.032)
    groups = [dict(source, id=1, recorded=1700000000, results=[old, gone])]
    page.route("**/studio/history", lambda r: r.fulfill(json={"ok": True, "groups": groups}))

    def sync(route):
        reads.append(route.request.post_data_json)
        route.fulfill(json=dict(source, ok=True, results=[sample, new], fingerprint="new-table"))

    def record(route):
        saves.append(route.request.post_data_json)
        groups[0]["results"] = [sample, new]
        route.fulfill(json={"ok": True, "groups": groups})

    page.route("**/studio/sync", sync)
    page.route("**/studio/record", record)
    # A successful login can leave a profile question and then a long download
    # in front of Studio. No manual refresh, second view or real cloud account.
    image = page.screenshot(clip={"x": 0, "y": 0, "width": 120, "height": 80})
    stages, polls, requests = [], [], []
    ready = False

    def login_frame(route):
        data = route.request.post_data_json
        assert data["login_only"] and not data["events"]
        stages.append(data["view"])
        if len(stages) == 1:
            return route.fulfill(body=image, content_type="image/png", headers={
                "X-Studio-Stage": "login", "X-Studio-Region": "0,0,120,80"})
        route.fulfill(status=204, headers={"X-Studio-Stage": "profiles"})

    def presets(route):
        polls.append(route.request.post_data_json["view"])
        route.fulfill(json={"ok": True, "status": "ready" if ready else "profiles"})

    def printers(route):
        requests.append(route)
        if len(requests) > 1:
            route.fulfill(json=listing)

    listing = {"ok": True, "status": "printers", "names": ["Unit 1", "Unit 2"], "printer": "Unit 1"}
    page.route("**/studio/connect", lambda r: r.fulfill(json={"ok": True, "status": "login"}))
    page.route("**/studio/frame", login_frame)
    page.route("**/studio/profiles", presets)
    page.route("**/studio/printers", printers)
    picker = page.locator("#cloudTarget")
    progress = page.locator("#cloudTargets [role=status]")
    with page.expect_response("**/studio/profiles"):
        page.click("#cloudConnect")
    expect(page.locator("#studioConsole")).to_be_hidden()
    expect(progress).to_have_text("Henter Bambu-profiler…")
    expect(progress).to_be_visible()
    expect(picker).to_be_disabled()
    expect(picker).to_have_attribute("aria-busy", "true")
    expect(page.locator("#cloudEnd")).to_be_enabled()
    page.clock.fast_forward(75000)
    assert polls and not requests
    ready = True
    expect(progress).to_have_text("Henter printere…")
    expect(page.locator("#cloudDiscover")).to_be_disabled()
    assert len(requests) == 1 and len(set(stages + polls + [requests[0].request.post_data_json["view"]])) == 1
    requests[0].fulfill(json=listing)
    expect(picker).to_have_value("Unit 1")
    expect(progress).to_be_hidden()
    expect(page.locator("#cloudConnectIntro")).to_be_hidden()
    expect(page.locator("#cloudSessionNote")).to_be_empty()
    page.unroute("**/studio/frame", login_frame)
    page.select_option("#cloudTarget", "Unit 2")
    page.click("#cloudDiscover")
    expect(picker).to_be_enabled()
    expect(picker).to_have_value("Unit 2")
    assert len(requests) == 2
    page.select_option("#cloudSide", "right")
    page.click("#cloudRead")
    expect(page.locator("#studioReview")).to_be_visible()
    expect(page.locator("#studioConsole")).to_be_hidden()
    expect(page.locator("#studioDevice")).to_have_value("Unit 2")
    expect(page.locator("#studioSide")).to_have_value("right")
    expect(page.locator("#studioSide")).to_be_disabled()
    expect(page.locator("#studioRows")).to_contain_text("Ændret fra 0.012")
    expect(page.locator("#studioComparison")).to_contain_text("2 nye eller ændrede · 1 fjernet fra printeren")
    assert len(reads) == 1 and reads[0]["side"] == "right" and reads[0]["printer"] == "Unit 2" and not saves
    page.click("#studioSave")
    expect(page.locator("#studioReview")).to_be_hidden()
    expect(page.locator("#cloudReadings")).to_contain_text("K 0.032")
    assert len(saves) == 1 and all(saves[0][key] == val for key, val in source.items())
    assert saves[0]["fingerprint"] == "new-table"
    page.click("#cloudRead")
    expect(page.locator("#studioComparison")).to_have_text("Tabellen er uændret.")
    page.click("#studioBack")
    # Reproduce the two official stages without starting any calibration.
    # After the user dismisses Studio's success notice the new table should
    # appear, while saving to the account still requires a separate click.
    page.route("**/studio/calibration", lambda r: r.fulfill(json={"ok": True, "status": "calibration"}))
    frames = []

    def official_stage(route):
        frames.append(route.request.post_data_json["focus"])
        # The first frame supplies real pixels from the offline client.
        if len(frames) == 1:
            return route.fallback()
        stage = "saved" if len(frames) == 2 else "ready"
        route.fulfill(status=204, headers={"X-Studio-Stage": stage})

    page.route("**/studio/frame", official_stage)
    page.click("#cloudCalibrate")
    expect(page.locator("#studioReview")).to_be_visible(timeout=12000)
    assert len(frames) >= 3 and set(frames) == {"calibration"}
    assert len(reads) == 3 and reads[-1]["side"] == "right" and len(saves) == 1
    page.click("#studioBack")
    page.click("#studioHide")
    # Closing the session while Studio is still downloading must cancel
    # discovery, even if an old timer fires after the browser is resumed.
    ready = False
    page.route("**/studio/printers", lambda r: r.fulfill(json={"ok": True, "status": "profiles"}))
    with page.expect_response("**/studio/profiles"):
        page.click("#cloudDiscover")
    expect(progress).to_be_visible()
    page.click("#cloudEnd")
    expect(page.locator("#cloudEnd")).to_be_hidden()
    count = len(polls)
    page.clock.fast_forward(5000)
    expect(progress).to_be_hidden()
    expect(page.locator("#cloudConnect")).to_be_enabled()
    assert len(polls) == count
    assert len(saves) == 1
    assert not errors, errors
    print("Print preview, private session, automatic post-login discovery, cancellation and K-value review OK")


def run(web_image, studio_image):
    volume = "fjord3d-studio-test-" + secrets.token_hex(10)
    login = secrets.token_hex(24)
    mount = volume + ":/run/fjord3d-studio"
    studio = server = ""
    docker("volume", "create", volume)
    try:
        studio = docker("run", "--network", "none", "--read-only", "--tmpfs",
                        "/tmp:rw,exec,nosuid,nodev,size=1536m", "--cap-drop=ALL",
                        "--security-opt=no-new-privileges", "--shm-size=256m",
                        "-d", "-v", mount, studio_image)
        server = docker("run", "-d", "-p", "127.0.0.1::8080", "-e", "QA_LOGIN=" + login,
                        "-v", mount + ":ro", web_image, "python", "-c", SERVER)
        url = "http://" + docker("port", server, "8080/tcp")
        for _ in range(120):
            try:
                with urllib.request.urlopen(url + "/api/health", timeout=2):
                    break
            except OSError:
                time.sleep(.25)
        else:
            raise RuntimeError("QA service did not start")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
            try:
                check(browser.new_page(), url, login)
            finally:
                browser.close()
    finally:
        for cid in (studio, server):
            if cid:
                docker("rm", "--force", cid)
        docker("volume", "rm", volume)


if __name__ == "__main__":
    run(*sys.argv[1:])
