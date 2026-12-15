"""Single private Studio instance for the Fjord3D print panel.

Runs only in the dedicated, disposable Compose service, without access to
the web application's files, authentication keys, accounts or database.
"""
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import re
import secrets
from socketserver import UnixStreamServer
import subprocess
import time

from PIL import ImageGrab
from Xlib import display, error, X, XK
from Xlib.ext import xtest

import navigation


SOCKET = Path("/run/fjord3d-studio/studio.sock")
HOME = Path("/tmp/room")
PLUGIN = HOME / ".config/BambuStudio/plugins/libbambu_networking.so"
WIDTH, HEIGHT = 1280, 900
MAX_UPLOAD = 512 * 1024 * 1024
SPECIAL = {"Backspace": "BackSpace", "Tab": "Tab", "Enter": "Return", "Escape": "Escape",
           "ArrowLeft": "Left", "ArrowRight": "Right", "ArrowUp": "Up", "ArrowDown": "Down",
           "Delete": "Delete", "Home": "Home", "End": "End"}


def spawn(*cmd):
    # No key events, images or Studio log output in the application log.
    return subprocess.Popen(cmd, cwd=HOME, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def initialize():
    HOME.mkdir(mode=0o700)
    os.environ.update(HOME=str(HOME), XDG_RUNTIME_DIR=str(HOME), DISPLAY=":77", GDK_BACKEND="x11",
                      LIBGL_ALWAYS_SOFTWARE="1", WEBKIT_DISABLE_DMABUF_RENDERER="1",
                      SSL_CERT_FILE="/etc/ssl/certs/ca-certificates.crt")
    config = HOME / ".config/BambuStudio/BambuStudio.conf"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({
        "app": {"language": "en_US", "tls_cert_store_accepted": "yes",
                "tls_accepted_cert_store_location": os.environ["SSL_CERT_FILE"],
                "play_slicing_video": False, "check_stable_update": False, "check_printer_presets": False},
        "models": [{"vendor": "BBL", "model": model, "nozzle_diameter": "0.4"}
                   for model in ("Bambu Lab H2D", "Bambu Lab H3C")],
    }))
    spawn("Xvfb", ":77", "-screen", "0", f"{WIDTH}x{HEIGHT}x24", "-nolisten", "tcp",
          "+extension", "GLX", "+extension", "RENDER")
    for _ in range(50):
        if Path("/tmp/.X11-unix/X77").exists():
            break
        time.sleep(.05)
    screen = display.Display()
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = subprocess.check_output(
        ["dbus-daemon", "--session", "--fork", "--print-address=1"], text=True, timeout=5).strip()
    spawn("openbox", "--config-file", "/service/window.xml")
    return screen


def keypress(screen, name):
    key = ord(name) if len(name) == 1 and 32 <= ord(name) <= 126 else XK.string_to_keysym(SPECIAL.get(name, ""))
    if not key:
        raise ValueError()
    code = screen.keysym_to_keycode(key)
    if not code:
        raise ValueError()
    upper = screen.keycode_to_keysym(code, 1) == key
    shift = screen.keysym_to_keycode(XK.XK_Shift_L)
    if upper:
        xtest.fake_input(screen, X.KeyPress, shift)
    xtest.fake_input(screen, X.KeyPress, code)
    xtest.fake_input(screen, X.KeyRelease, code)
    if upper:
        xtest.fake_input(screen, X.KeyRelease, shift)


def interact(screen, events, login=None):
    if not isinstance(events, list) or len(events) > 160:
        raise ValueError()
    for evt in events:
        if login and navigation.active(screen) != ("Login", login):
            return
        if not isinstance(evt, dict):
            raise ValueError()
        if isinstance(evt.get("key"), str):
            keypress(screen, evt["key"])
            continue
        x, y, button = evt.get("x"), evt.get("y"), evt.get("button")
        if (type(x) is not int or type(y) is not int or type(button) is not int
                or not 0 <= x < WIDTH or not 0 <= y < HEIGHT or button not in (0, 1, 4, 5, 6, 7)):
            raise ValueError()
        if login:
            left, top, w, h = login
            if not (left <= x < left + w and top <= y < top + h):
                raise ValueError()
        xtest.fake_input(screen, X.MotionNotify, x=x, y=y)
        if button:
            xtest.fake_input(screen, X.ButtonPress, button)
            xtest.fake_input(screen, X.ButtonRelease, button)
    screen.sync()


def studio_action(room, action, args):
    """Handle Studio login, profile download and navigation. No job commands."""
    screen = room.screen
    setup = action in ("/connect", "/printers", "/print")
    try:
        if action == "/profiles":
            if not PLUGIN.is_file() or navigation.active(screen)[0] == "Login":
                return {"error": "login"}
            return {"status": navigation.profile_step(screen)}
        if setup and PLUGIN.is_file() and navigation.active(screen)[0] in navigation.PROFILE_WINDOWS:
            return {"status": "profiles"}
        if action == "/connect":
            navigation.sign_in(screen, PLUGIN)
            return {"status": "login"}
        if action == "/calibrations":
            return navigation.read_history(screen)
        if action == "/print":
            if room.plate == "-":
                return {"error": "plate"}
            if not PLUGIN.is_file() or navigation.print_login_needed(screen):
                return {"status": "setup"}
            navigation.open_print_dialog(screen)
            return {"status": "print"}
        if not PLUGIN.is_file() or navigation.active(screen)[0] == "Login":
            return {"error": "login"}
        if action == "/printers":
            return navigation.printers(screen)
        expected = args.get("printer", "")
        if not isinstance(expected, str) or len(expected) > 96:
            return {"error": "format"}
        if action == "/sync":
            side = args.get("side", "")
            if side not in ("", "left", "right"):
                return {"error": "format"}
            return navigation.sync(screen, side, expected)
        if action in ("/device", "/calibration"):
            navigation.navigate(screen, action[1:].capitalize(), expected)
            return {"status": action[1:]}
    except navigation.NavigationError as exc:
        # Studio can defer the question until after it has loaded the account.
        if setup and PLUGIN.is_file() and navigation.active(screen)[0] in navigation.PROFILE_WINDOWS:
            return {"status": "profiles"}
        if str(exc) == "tip" and action in ("/print", "/connect"):
            return {"status": "tip"}
        return {"error": str(exc)}
    except (OSError, ValueError, subprocess.SubprocessError, error.XError):
        return {"error": "unavailable"}
    return {"error": "format"}


def panel_stage(screen):
    """Expose only the next setup step, never a window title or account name."""
    steps = {"Install network plug-in": "install", "Downloading Bambu Network Plug-in": "downloading",
             "Login": "login", "Flow Dynamics Calibration Result": "calibration",
             **{name: "profiles" for name in navigation.PROFILE_WINDOWS}}
    try:
        active = screen.screen().root.get_full_property(screen.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
        if active and active.value[0]:
            window = screen.create_resource_object("window", int(active.value[0]))
            step = steps.get(window.get_wm_name())
            if step:
                return step
    except (error.XError, IndexError, UnicodeError):
        pass
    return "ready" if PLUGIN.is_file() else "setup"


class Room(UnixStreamServer):
    owner = ""
    view = ""
    plate = "-"
    process = None
    frame = checked_notice = None
    saved = False
    started = touched = 0

    def expired(self):
        now = time.monotonic()
        return self.owner and (now - self.touched > 1800 or now - self.started > 7200
                               or self.process is None or self.process.poll() is not None)

    def launch(self, source, size, owner, plate):
        args = []
        if size:
            path = HOME / "Fjord3D.gcode.3mf"
            pending = HOME / "next.3mf"
            try:
                with pending.open("xb") as target:
                    while size:
                        chunk = source.read(min(size, 256 * 1024))
                        if not chunk:
                            raise ValueError()
                        target.write(chunk)
                        size -= len(chunk)
                if self.process is not None:
                    # Only reached after explicit confirmation to switch the
                    # plate in this same user's temporary Studio session.
                    self.process.terminate()
                    self.process.wait(timeout=6)
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)
            args.append(str(path))
        self.plate, self.owner = plate, owner
        self.touched = time.monotonic()
        if not self.started:
            self.started = self.touched
        self.process = spawn("/opt/bambu-studio/appdir/AppRun", *args)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def reply(self, status, data=b"", stage="", region=None):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        if stage:
            self.send_header("X-Studio-Stage", stage)
        if region:
            self.send_header("X-Studio-Region", ",".join(map(str, region)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_POST(self):
        room = self.server
        owner = self.headers.get("X-Owner", "")
        plate = self.headers.get("X-Plate", "")
        view = self.headers.get("X-View", "")
        if not re.fullmatch("[0-9a-f]{64}", owner):
            return self.reply(403)
        if room.owner and not secrets.compare_digest(room.owner, owner):
            return self.reply(409)
        if room.expired():
            return self.reply(410)
        try:
            size = int(self.headers["Content-Length"])
            if self.path == "/probe":
                if room.owner and plate != "-" and plate != room.plate:
                    return self.reply(423)
                return self.reply(204 if room.owner else 200)
            if self.path in ("/open", "/switch"):
                if (size < 0 or size > MAX_UPLOAD or (size and not re.fullmatch("[0-9a-f]{64}", plate))
                        or not re.fullmatch("[0-9a-f]{32}", view)):
                    return self.reply(400)
                if self.path == "/switch":
                    if not room.owner or not size:
                        return self.reply(410)
                    if room.view != view:
                        return self.reply(412)
                    room.launch(self.rfile, size, owner, plate)
                    room.frame = None
                elif room.owner:
                    if size or (plate != "-" and plate != room.plate):
                        return self.reply(423)
                    room.frame = None
                else:
                    if not size and plate != "-":
                        return self.reply(410)
                    room.owner = owner
                    room.screen = initialize()
                    room.launch(self.rfile, size, owner, plate)
                room.view = view
                room.touched = time.monotonic()
                return self.reply(200)
            if not room.owner:
                return self.reply(410)
            if self.path != "/logout" and room.view != view:
                return self.reply(412)
            if self.path in ("/close", "/logout"):
                room.started = -1e8
                return self.reply(200)
            if self.path in ("/calibrations", "/sync", "/connect", "/profiles", "/device", "/calibration", "/print", "/printers"):
                if not 0 <= size <= 8192:
                    return self.reply(400)
                args = json.loads(self.rfile.read(size)) if size else {}
                if not isinstance(args, dict):
                    return self.reply(400)
                result = studio_action(room, self.path, args)
                room.touched = time.monotonic()
                room.frame = None
                return self.reply(200, json.dumps(result, allow_nan=False, sort_keys=True).encode())
            if self.path != "/frame" or not 0 < size <= 8192:
                return self.reply(400)
            request = json.loads(self.rfile.read(size))
            events = request["events"]
            only_login = request.get("login_only") is True
            if events:
                if request.get("focus") == "tip":
                    # The user has reviewed this particular informational notice.
                    # Never acknowledge print warnings, terms or device commands.
                    if events == [{"key": "Escape"}] and navigation.active(room.screen)[0] == "Parameter recommendation":
                        interact(room.screen, events)
                elif only_login:
                    title, bounds = navigation.active(room.screen)
                    if title == "Login":
                        interact(room.screen, events, bounds)
                else:
                    interact(room.screen, events)
                time.sleep(.04)
            room.touched = time.monotonic()
            stage = panel_stage(room.screen)
            region = None
            if only_login:
                title, bounds = navigation.active(room.screen)
                x, y, w, h = bounds
                if (stage != "login" or title != "Login" or not 0 <= x < x+w <= WIDTH
                        or not 0 <= y < y+h <= HEIGHT):
                    room.frame = None
                    return self.reply(204, stage=stage)
                frame = navigation.crop((x, y, x + w, y + h))
                if navigation.active(room.screen) != (title, bounds):
                    room.frame = None
                    return self.reply(204, stage="login")
                region = bounds
            else:
                focus = request.get("focus")
                title, bounds = navigation.active(room.screen)
                if title.endswith(" info") and focus == "calibration":
                    if room.checked_notice != bounds:
                        room.saved = navigation.saved_notice()
                        room.checked_notice = bounds if room.saved else None
                    if room.saved:
                        stage = "saved"
                else:
                    room.checked_notice = None
                if focus == "tip":
                    if title != "Parameter recommendation":
                        room.frame = None
                        return self.reply(204, stage=stage)
                    region = bounds
                    stage = "tip"
                elif focus == "print" and title == "Send print job":
                    x, y, w, h = bounds
                    if 0 <= x < x + w <= WIDTH and 0 <= y < y + h <= HEIGHT:
                        region = bounds
                        stage = "print"
                elif focus == "print" and navigation.main(room.screen):
                    room.frame = None
                    return self.reply(204, stage="review_closed")
                elif focus in ("device", "calibration") and bounds == (0, 0, WIDTH, HEIGHT):
                    # Only the selected tab, without the desktop or Studio menu bar.
                    region = (0, 71, WIDTH, HEIGHT - 71)
                if region:
                    x, y, w, h = region
                    frame = navigation.crop((x, y, x + w, y + h))
                    if stage == "tip" and min(frame.convert("L").getextrema()) > 180:
                        # The X11 window exists briefly before the tip has been drawn.
                        room.frame = None
                        return self.reply(204, stage=stage)
                    if navigation.active(room.screen) != (title, bounds):
                        room.frame = None
                        return self.reply(204, stage=stage)
                else:
                    frame = ImageGrab.grab(xdisplay=os.environ["DISPLAY"])
            if room.frame is not None and frame.size == room.frame.size and frame.tobytes() == room.frame.tobytes():
                return self.reply(204, stage=stage, region=region)
            buffer = io.BytesIO()
            frame.save(buffer, "JPEG", quality=88, subsampling=0)
            self.reply(200, buffer.getvalue(), stage, region)
            room.frame = frame
        except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            return self.reply(400)


if __name__ == "__main__":
    os.umask(0o077)
    SOCKET.unlink(missing_ok=True)
    with Room(str(SOCKET), Handler) as room:
        room.timeout = 1
        # Compose restarts the container with a clean tmpfs, including a new
        # HOME, X server and browser state, before another user can connect.
        while not room.expired():
            room.handle_request()
