"""Read the history view using Studio's normal UI inside the isolated display.

Only named navigation controls are supported. No remote coordinates, file
paths, command names or OCR patterns are accepted by this module.
"""
import io
import json
import re
import subprocess
import time

from PIL import Image, ImageChops, ImageGrab, ImageOps
from Xlib import X, XK, error
from Xlib.ext import xtest

from presets import is_preset_question


HISTORY = "Flow Dynamics Calibration Result"
PROFILE_WINDOWS = ("Synchronization", "Loading")
MAIN_BAR = (50, 34, 1044, 64)
DEVICE_LABEL = (52, 79, 214, 115)
FLOW_PAGE = (5, 127, 205, 168)
HISTORY_BUTTONS = (650, 822, 1055, 860)


class NavigationError(Exception):
    pass


def active(screen):
    try:
        root = screen.screen().root
        wid = root.get_full_property(screen.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
        if wid and wid.value[0]:
            win = screen.create_resource_object("window", int(wid.value[0]))
            if win.get_wm_class() == ("bambu-studio", "BambuStudio"):
                geo = win.get_geometry()
                loc = root.translate_coords(win, 0, 0)
                return win.get_wm_name() or "", (loc.x, loc.y, geo.width, geo.height)
    except (error.XError, IndexError, UnicodeError):
        pass
    return "", (0, 0, 0, 0)


def crop(box):
    return ImageGrab.grab(bbox=box, xdisplay=":77")


def words(image, reverse=False, psm=7):
    """Recognize the pinned English UI locally, restricted to the named controls."""
    source = image.convert("L")
    if reverse:
        source = ImageOps.invert(source)
    source = source.resize((source.width * 4, source.height * 4), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    ImageOps.expand(ImageOps.autocontrast(source), border=20, fill="white").save(buffer, "PNG")
    tsv = subprocess.check_output(
        ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", str(psm), "tsv"],
        input=buffer.getvalue(), stderr=subprocess.DEVNULL, timeout=2,
        env={"LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1", "PATH": "/usr/bin:/bin"})
    found = []
    for line in tsv.decode().splitlines():
        fields = line.split("\t")
        if fields[0] == "5" and len(fields) == 12 and fields[-1].strip():
            x, y, width, height = map(int, fields[6:10])
            found.append((fields[-1].strip(), int((x - 20 + width / 2) / 4),
                          int((y - 20 + height / 2) / 4), float(fields[10])))
    return found


def text_at(box, reverse=False):
    return " ".join(item[0] for item in words(crop(box), reverse) if item[3] >= 45)


def saved_notice():
    try:
        return inspect_table("saved").get("saved") is True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def main(screen):
    name, bounds = active(screen)
    return bool(name) and bounds == (0, 0, 1280, 900)


def press_label(screen, box, label, *, reverse=False, require=(), psm=7):
    """Act only on one exact label in an unchanged, known window."""
    before = active(screen)
    if not before[0]:
        raise NavigationError("window")
    image = crop(box)
    found = words(image, reverse, psm)
    text = [w[0] for w in found]
    tokens = label.split()
    hits = [n for n in range(len(text)) if text[n:n + len(tokens)] == tokens]
    if len(hits) != 1 or not all(item in text for item in require):
        raise NavigationError("label")
    match = found[hits[0]:hits[0] + len(tokens)]
    if min(item[3] for item in match) < 50:
        raise NavigationError("label")
    _, x, y, _ = match[0]
    click_unchanged(screen, before, image, box, x, y)


def click_unchanged(screen, before, image, box, x, y):
    if before != active(screen) or ImageChops.difference(crop(box), image).getbbox():
        raise NavigationError("changed")
    xtest.fake_input(screen, X.MotionNotify, x=x + box[0], y=y + box[1])
    xtest.fake_input(screen, X.ButtonPress, 1)
    xtest.fake_input(screen, X.ButtonRelease, 1)
    screen.sync()


def preset_prompt_matches(image):
    # Some Studio builds expose no usable text via AT-SPI. The English
    # dialog still renders the question next to the 64px information icon.
    try:
        state = subprocess.check_output(["/usr/bin/python3", "/service/presets.py"],
                                        timeout=2, stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        state = "missing"
    if state == "match":
        return True
    if state == "different":
        return False
    body = image.crop((104, 7, image.width - 4, image.height - 35))
    text = " ".join(entry[0] for entry in words(body, psm=6))
    return is_preset_question(text)


def preset_yes_button(image):
    # This specific MsgDialog has two 58x24 controls with 20px spacing.
    # Require the green primary control and verify the Yes/No order.
    w, h = image.size
    primary = image.crop((w - 157, h - 31, w - 117, h - 13)).convert("RGB")
    green = sum(1 for r, g, b in primary.get_flattened_data() if g > 120 and g > r * 1.6 and g > b * 1.2)
    if green < 440:
        return False
    yes = words(primary, reverse=True)
    if len(yes) == 1 and yes[0][0] == "Yes" and yes[0][3] >= 50:
        return True
    # Small white-on-green text is sometimes unreadable. The adjacent No
    # label is drawn on white and can independently confirm the layout.
    no = words(image.crop((w - 79, h - 31, w - 39, h - 13)))
    return len(no) == 1 and no[0][0] == "No" and no[0][3] >= 50


def profile_step(screen):
    """One bounded login step. Never answer other notices or press a default key."""
    before = active(screen)
    title, (x, y, w, h) = before
    if title != "Synchronization":
        return "profiles" if title == "Loading" else "ready"
    if not (400 <= w <= 900 and 100 <= h <= 300 and 0 <= x <= 1280-w and 0 <= y <= 900-h):
        raise NavigationError("profiles")
    box = x, y, x + w, y + h
    # X11 announces the modal before its first draw.
    time.sleep(.15)
    image = crop(box)
    if not preset_prompt_matches(image):
        raise NavigationError("profiles")
    if not preset_yes_button(image):
        raise NavigationError("profile_button")
    click_unchanged(screen, before, image, box, w - 137, h - 22)
    for _ in range(10):
        time.sleep(.1)
        if active(screen)[0] != "Synchronization":
            return "profiles"
    raise NavigationError("changed")


def nav_tab(screen, label):
    if not main(screen) or label not in ("Calibration", "Device", "Preview"):
        raise NavigationError("window")
    press_label(screen, MAIN_BAR, label, reverse=True, require=("Prepare", "Preview", "Device"))
    time.sleep(.45)


def inspect_table(side=""):
    data = subprocess.check_output(
        ["/usr/bin/python3", "/service/calibrations.py", side], stderr=subprocess.DEVNULL, timeout=7)
    return json.loads(data)


def identity(screen, result):
    area = result.pop("diameter_box", None)
    if active(screen)[0] != HISTORY:
        raise NavigationError("dialog")
    if area:
        x, y, width, height = area
        if 0 <= x < 1164 and 0 <= y < 860 and 120 <= width <= 900 and 22 <= height <= 42:
            label = text_at((x + 16, y + 1, x + 112, y + height - 1))
            diameter = re.fullmatch(r"(0[.,][2468])\s*mm", label)
            if diameter:
                result["diameter"] = diameter.group(1).replace(",", ".")
    if text_at(FLOW_PAGE) == "Flow Dynamics" and active(screen)[1][0] > DEVICE_LABEL[2]:
        name = text_at(DEVICE_LABEL)
        if name and name != "No printer" and name.isprintable():
            result["printer"] = name[:96]
    return result


def printer_popup(screen):
    # The printer menu is a custom painted wxPopupWindow. It does not expose
    # row labels through AT-SPI. Only read this exact popup on the pinned build.
    windows = []
    for window in screen.screen().root.query_tree().children:
        try:
            if (window.get_attributes().map_state != X.IsViewable
                    or window.get_wm_class() != ("bambu-studio", "BambuStudio")
                    or window.get_wm_name() != "bambu-studio"):
                continue
            g = window.get_geometry()
            if (g.x, g.y, g.width, g.height) == (0, 121, 264, 364):
                windows.append(window.id)
        except (error.XError, UnicodeError):
            continue
    return windows[0] if len(windows) == 1 else None


def printer_rows(image):
    """Only unambiguous rows. Truncated and wrapped names need manual selection."""
    by_line = {}
    for word, x, y, confidence in words(image, psm=6):
        if not 0 <= y < 350:
            continue
        by_line.setdefault(y // 35, []).append((word, x, y, confidence))
    visible = {}
    for row, fields in by_line.items():
        name = " ".join(field[0] for field in fields).strip()
        if (not name or not name.isprintable() or name.endswith(("...", "…")) or len(name) > 96
                or any(conf < 55 or abs(y - (row*35 + 17)) > 11 for _, x, y, conf in fields)):
            continue
        visible[name] = row if name not in visible else None
    return {name: row for name, row in visible.items() if row is not None}


def picker(screen, requested=""):
    """Read or switch the Calibration view's printer, never a print destination."""
    previous = active(screen)
    if not main(screen) or text_at(FLOW_PAGE) != "Flow Dynamics" or printer_popup(screen):
        raise NavigationError("select")
    if previous != active(screen):
        raise NavigationError("changed")
    xtest.fake_input(screen, X.MotionNotify, x=170, y=98)
    xtest.fake_input(screen, X.ButtonPress, 1)
    xtest.fake_input(screen, X.ButtonRelease, 1)
    screen.sync()
    for _ in range(10):
        time.sleep(.15)
        popup = printer_popup(screen)
        if popup:
            break
    if not popup:
        raise NavigationError("select")
    try:
        box = (32, 123, 245, 473)
        rows = {}
        for _ in range(4):
            time.sleep(.25)
            if printer_popup(screen) != popup or previous != active(screen):
                raise NavigationError("changed")
            image = crop(box)
            rows = printer_rows(image)
            if (requested in rows if requested else rows):
                break
        if not requested:
            return list(rows)
        if requested not in rows:
            raise NavigationError("select")
        if (printer_popup(screen) != popup or previous != active(screen)
                or ImageChops.difference(image, crop(box)).getbbox()):
            raise NavigationError("changed")
        xtest.fake_input(screen, X.MotionNotify, x=88, y=140 + rows[requested] * 35)
        xtest.fake_input(screen, X.ButtonPress, 1)
        xtest.fake_input(screen, X.ButtonRelease, 1)
        screen.sync()
        time.sleep(.4)
    finally:
        if printer_popup(screen) == popup and previous == active(screen):
            key = screen.keysym_to_keycode(XK.XK_Escape)
            xtest.fake_input(screen, X.KeyPress, key)
            xtest.fake_input(screen, X.KeyRelease, key)
            screen.sync()
            time.sleep(.15)
    for _ in range(14):
        if main(screen) and not printer_popup(screen) and text_at(DEVICE_LABEL) == requested:
            return [requested]
        time.sleep(.25)
    raise NavigationError("select")


def calibration_page(screen, expected=""):
    if active(screen)[0] == HISTORY:
        dismiss_history(screen)
    wait_main(screen, 6)
    nav_tab(screen, "Calibration")
    deadline = time.monotonic() + 4
    while not main(screen) or text_at(FLOW_PAGE) != "Flow Dynamics":
        if time.monotonic() >= deadline:
            raise NavigationError("select")
        time.sleep(.2)
    if expected and text_at(DEVICE_LABEL) != expected:
        picker(screen, expected)


def printers(screen):
    calibration_page(screen)
    names = picker(screen)
    if not names:
        raise NavigationError("select")
    selected = text_at(DEVICE_LABEL)
    return {"status": "printers", "names": names, "printer": selected if selected in names else ""}


def print_login_needed(screen):
    """Check Studio's own sign-in control after loading a new plate.

    The official session can expire while the plug-in remains installed.
    Keep the account, credentials and cookies inside Studio.
    """
    if active(screen)[0] == "Send print job":
        return False
    if active(screen)[0] == "Login":
        return True
    if active(screen)[0] == HISTORY:
        dismiss_history(screen)
    wait_main(screen)
    if active(screen)[0] != "Fjord3D.gcode":
        raise NavigationError("plate")
    home(screen)
    if not main(screen):
        raise NavigationError("window")
    names = [name for name, _, _, confidence in words(crop((65, 90, 176, 139)), psm=6) if confidence >= 50]
    if names == ["Login/", "Register"]:
        return True
    nav_tab(screen, "Preview")
    return False


def open_print_dialog(screen):
    """Open Studio's *review* dialog. Approval is always a separate user action."""
    if active(screen)[0] == "Send print job":
        return
    if active(screen)[0] == HISTORY:
        dismiss_history(screen)
    wait_main(screen)
    if active(screen)[0] != "Fjord3D.gcode":
        raise NavigationError("plate")
    button = (1169, 37, 1270, 61)
    if text_at(button, reverse=True) != "Print plate":
        nav_tab(screen, "Preview")
    deadline = time.monotonic() + 10
    while main(screen) and active(screen)[0] == "Fjord3D.gcode":
        if text_at(button, reverse=True) == "Print plate":
            green = sum(1 for r, g, b in crop(button).convert("RGB").get_flattened_data()
                        if g > 110 and g > r * 1.6 and g > b * 1.2)
            if green > 900:
                press_label(screen, button, "Print plate", reverse=True)
                wait_for(screen, "Send print job", 9)
                return
        if time.monotonic() >= deadline:
            break
        time.sleep(.3)
    if active(screen)[0] == "Parameter recommendation":
        raise NavigationError("tip")
    raise NavigationError("plate")


def show_history(screen, expected=""):
    calibration_page(screen, expected)
    deadline = time.monotonic() + 4
    while True:
        if not main(screen):
            raise NavigationError("select")
        if text_at(FLOW_PAGE) == "Flow Dynamics" and (not expected or text_at(DEVICE_LABEL) == expected):
            try:
                press_label(screen, HISTORY_BUTTONS, "Manage Result", require=("Manual", "Calibration"))
                break
            except NavigationError as exc:
                if str(exc) != "label":
                    raise
        if time.monotonic() >= deadline:
            raise NavigationError("select")
        time.sleep(.25)
    for _ in range(20):
        time.sleep(.1)
        if active(screen)[0] == HISTORY:
            return
    raise NavigationError("dialog")


def read_history(screen, side=""):
    if side not in ("", "left", "right"):
        raise NavigationError("format")
    deadline = time.monotonic() + 6
    while active(screen)[0] == HISTORY:
        result = inspect_table(side)
        if result.get("error") != "loading" or time.monotonic() >= deadline:
            return identity(screen, result)
        time.sleep(.25)
    raise NavigationError("dialog")


def dismiss_history(screen):
    if active(screen)[0] != HISTORY:
        raise NavigationError("window")
    escape = screen.keysym_to_keycode(XK.XK_Escape)
    xtest.fake_input(screen, X.KeyPress, escape)
    xtest.fake_input(screen, X.KeyRelease, escape)
    screen.sync()
    for _ in range(12):
        time.sleep(.1)
        if main(screen):
            return
    raise NavigationError("window")


def wait_for(screen, title, seconds=4):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        name, bounds = active(screen)
        if name == "Parameter recommendation":
            raise NavigationError("tip")
        if name == title:
            return bounds
        time.sleep(.15)
    raise NavigationError("window")


def install_plugin(screen):
    if main(screen):
        nav_tab(screen, "Device")
    x, y, w, h = wait_for(screen, "Install network plug-in")
    if w != 430 or h < 129 or "Install network plug-in" not in text_at((x + 40, y + 21, x + 385, y + 56)):
        raise NavigationError("install")
    press_label(screen, (x + 220, y + 70, x + w - 5, y + 135),
                "Install Network Plug-in", reverse=True, psm=6)
    return wait_for(screen, "Downloading Bambu Network Plug-in")


def finish_install(screen, timeout=25):
    title = "Downloading Bambu Network Plug-in"
    x, y, w, h = wait_for(screen, title)
    if w != 438 or h != 104:
        raise NavigationError("install")
    done = (x + 10, y + 22, x + 280, y + 52)
    button = (x + 372, y + 52, x + 405, y + 69)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and active(screen)[0] == title:
        if text_at(done) == "Install successfully." and text_at(button) == "OK":
            press_label(screen, button, "OK")
            time.sleep(1.2)
            return
        time.sleep(.5)
    raise NavigationError("install")


def wait_main(screen, timeout=15):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if active(screen)[0] == "Parameter recommendation":
            raise NavigationError("tip")
        if main(screen):
            # The first fullscreen X window precedes the toolbar on cold starts.
            names = {word[0] for word in words(crop(MAIN_BAR), reverse=True)}
            if {"Prepare", "Device", "Calibration", "Preview"} <= names and main(screen):
                return
        time.sleep(.2)
    raise NavigationError("window")


def home(screen):
    if not main(screen):
        raise NavigationError("window")
    # The home tab is an icon, always to the left of the Prepare tab.
    toolbar = [w[0] for w in words(crop(MAIN_BAR), reverse=True)]
    if not all(name in toolbar for name in ("Prepare", "Device", "Calibration")) or not main(screen):
        raise NavigationError("label")
    xtest.fake_input(screen, X.MotionNotify, x=21, y=49)
    xtest.fake_input(screen, X.ButtonPress, 1)
    xtest.fake_input(screen, X.ButtonRelease, 1)
    screen.sync()
    time.sleep(.65)


def sign_in(screen, plugin):
    """User requested installation and login. Studio handles its own login UI."""
    title = active(screen)[0]
    if title == "Login":
        return
    if title == "Downloading Bambu Network Plug-in":
        finish_install(screen)
    elif not plugin.is_file() or title == "Install network plug-in":
        if title != "Install network plug-in":
            wait_main(screen)
        install_plugin(screen)
        finish_install(screen)
    wait_main(screen)
    home(screen)
    if not main(screen):
        raise NavigationError("login")
    press_label(screen, (65, 90, 176, 139), "Login/ Register", psm=6)
    wait_for(screen, "Login", 6)


def navigate(screen, tab, expected=""):
    if expected:
        calibration_page(screen, expected)
        if text_at(DEVICE_LABEL) != expected:
            raise NavigationError("select")
        if tab == "Calibration":
            return
    if active(screen)[0] == HISTORY:
        dismiss_history(screen)
    wait_main(screen)
    nav_tab(screen, tab)


def sync(screen, side, expected):
    """Refresh Studio's history. Refuse to associate results to a different device."""
    show_history(screen, expected)
    result = read_history(screen, side)
    if expected and result.get("printer") != expected:
        raise NavigationError("select")
    if side and side != result.get("side") and not result.get("error"):
        raise NavigationError("side")
    return result
