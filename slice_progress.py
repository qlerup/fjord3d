"""Bambu Studio reports stages over a FIFO and layers in its private G-code stream."""
from contextlib import contextmanager
import base64
import json
import math
import struct
import os
from pathlib import Path
import re
import tempfile


_STAGES = {
    "Start to load files": "Indlæser modeller",
    "Loading files finished": "Modeller indlæst",
    "Prepare slicing": "Forbereder slicing",
    "Slicing begins": "Starter slicing",
    "Slicing mesh": "Opdeler modellen i lag",
    "Generating walls": "Genererer væglinjer",
    "Generating infill regions": "Beregner områder til fyld",
    "Generating infill toolpath": "Genererer fyldlinjer",
    "Checking support necessity": "Tjekker behovet for støtte",
    "Generating support": "Genererer støttestrukturer",
    "Detect overhangs for auto-lift": "Kontrollerer udhæng",
    "Optimizing toolpath": "Optimerer dysens bevægelser",
    "Generating G-code": "Skriver G-kode",
    "Smoothing z direction speed": "Justerer hastigheden i Z-retningen",
    "Exporting G-code": "Eksporterer G-kode",
    "Slicing finished": "Klargør printfil",
    "Generate thumbnails": "Danner miniaturebilleder",
    "Exporting 3mf": "Pakker 3MF-fil",
    "All done, Success": "Kontrollerer printfil",
}

_LAYER = re.compile(rb"(?m)^;[ \t]*layer num/total_layer_count:[ \t]*(\d{1,8})/(\d{1,8})\r?\n")


# Only send coordinates and a feature index, never raw printer commands or comments.
# The scene consumes 9 bytes per line: feature + four signed 0.02 mm coordinates.
_FEATURE = {
    b"Outer wall": 0, b"Inner wall": 0, b"Overhang wall": 0,
    b"Sparse infill": 1, b"Internal solid infill": 1,
    b"Support": 2, b"Support transition": 2, b"Support interface": 2,
    b"Top surface": 3, b"Bottom surface": 3, b"Bridge": 3, b"Internal Bridge": 3,
    b"Gap infill": 1, b"Ironing": 3,
}
_Z = re.compile(rb"(?m)^; Z_HEIGHT: *([0-9.]{1,12}) *\r?\n")
_ARG = re.compile(rb"([XYEIJ])([-+]?(?:\d{1,9}(?:\.\d{0,10})?|\.\d{1,10}))(?=\s|$)")
_SEGMENT = struct.Struct("<Bhhhh")
_MAX_LINES = 2048


def _sample_layer(text, z):
    # Studio normally writes absolute XY and relative E. Start with unknown XY
    # so a partial layer can never draw a line from the bed origin.
    x = y = e = feature = None
    relative, relative_e, skip = False, True, False
    segments = bytearray()

    def add(ax, ay, bx, by):
        if len(segments) >= _MAX_LINES * _SEGMENT.size:
            return
        coords = tuple(round(v * 50) for v in (ax, ay, bx, by))
        if coords[:2] != coords[2:] and min(coords) >= -32768 and max(coords) <= 32767:
            segments.extend(_SEGMENT.pack(feature, *coords))

    for line in text.splitlines():
        if len(segments) >= _MAX_LINES * _SEGMENT.size:
            break
        if line.startswith(b";"):
            label = line[1:].strip()
            if label in (b"CHANGE_LAYER", b"MACHINE_END_GCODE_START", b"EXECUTABLE_BLOCK_END"):
                break
            if label.startswith(b"FEATURE:"):
                feature = _FEATURE.get(label[8:].strip())
            elif label.startswith((b"WIPE_START", b"FLUSH_START", b"FilamentChangeGCodeStart", b"WIPE_TOWER_START")):
                skip = True
            elif label.startswith((b"WIPE_END", b"FLUSH_END", b"FilamentChangeGCodeEnd", b"WIPE_TOWER_END")):
                skip = False
            continue
        code = line.partition(b";")[0].strip()
        cmd = code.partition(b" ")[0]
        if cmd in (b"G90", b"G91"):
            relative = cmd == b"G91"
        elif cmd in (b"M82", b"M83"):
            relative_e = cmd == b"M83"
        elif cmd in (b"G0", b"G1", b"G2", b"G3", b"G92"):
            args = {k: float(v) for k, v in _ARG.findall(code)}
            if cmd == b"G92":
                x, y, e = args.get(b"X", x), args.get(b"Y", y), args.get(b"E", e)
                continue
            ax, ay = x, y
            if relative:
                if x is not None:
                    x += args.get(b"X", 0)
                if y is not None:
                    y += args.get(b"Y", 0)
            else:
                x, y = args.get(b"X", x), args.get(b"Y", y)
            if b"E" not in args:
                continue
            de = args[b"E"] if relative_e else args[b"E"] - (e if e is not None else args[b"E"])
            e = (e or 0) + de if relative_e else args[b"E"]
            if feature is None or skip or de <= 0 or None in (ax, ay, x, y):
                continue
            if cmd in (b"G2", b"G3"):
                if not (b"I" in args or b"J" in args):
                    continue
                cx, cy = ax + args.get(b"I", 0), ay + args.get(b"J", 0)
                radius = math.hypot(ax-cx, ay-cy)
                start = math.atan2(ay-cy, ax-cx)
                angle = math.atan2(y-cy, x-cx) - start
                if cmd == b"G2" and angle >= 0:
                    angle -= math.tau
                elif cmd == b"G3" and angle <= 0:
                    angle += math.tau
                steps = min(128, max(2, math.ceil(abs(angle) * radius)))
                for i in range(1, steps):
                    t = start + angle * i / steps
                    bx, by = cx + radius * math.cos(t), cy + radius * math.sin(t)
                    add(ax, ay, bx, by)
                    ax, ay = bx, by
            add(ax, ay, x, y)
    if segments:
        return {"z": z, "lines": base64.b64encode(segments).decode("ascii")}


def preview_sample(tail):
    # Ignore the unfinished last command. Prefer the latest layer with paths.
    end = tail.rfind(b"\n")
    for marker in list(_Z.finditer(tail))[-2:][::-1]:
        try:
            z = float(marker[1])
            if 0 < z <= 2000 and marker.end() < end:
                sample = _sample_layer(tail[marker.end():end], z)
                if sample:
                    return sample
        except (ValueError, OverflowError):
            continue
    return None


class Progress:
    def __init__(self, directory: Path, pipe: int):
        self.directory = directory
        self.pipe = pipe
        self.buffer = b""
        self.data = {}
        self.last = {}
        self.sample_key = None

    def _read_events(self):
        while True:
            try:
                chunk = os.read(self.pipe, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            lines = (self.buffer + chunk).split(b"\n")
            self.buffer = lines.pop()[:8192]
            for line in lines:
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                percent = event.get("total_percent")
                if type(percent) is not int or not 0 <= percent <= 100:
                    continue
                # Studio's 100% still precedes verification and publication.
                self.data.update(stage=_STAGES.get(str(event.get("message")), "Slicer modellen"),
                                 percent=min(percent, 99))

    def _read_layer(self):
        # Only inspect this invocation's private TMPDIR. No model or library scans.
        for path in self.directory.glob("bamboo_model/*/*/Metadata/.*.gcode*"):
            if not path.name.endswith((".gcode.tmp", ".gcode")) or path.is_symlink():
                continue
            try:
                with path.open("rb") as stream:
                    stat = os.fstat(stream.fileno())
                    key = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
                    if key == self.sample_key:
                        continue
                    stream.seek(max(0, stat.st_size - 256 * 1024))
                    tail = stream.read(256 * 1024)
                    self.sample_key = key
                    markers = _LAYER.findall(tail)
            except OSError:
                continue  # Studio renames the temporary file during export.
            if sample := preview_sample(tail):
                self.data["preview"] = sample
            if markers:
                layer, total = map(int, markers[-1])
                if 0 < layer <= total and layer >= self.data.get("layer", 0):
                    self.data.update(layer=layer, layers=total)

    def poll(self):
        self._read_events()
        self._read_layer()
        if self.last != self.data:
            self.last = self.data.copy()
            return self.last
        return None


@contextmanager
def observe(command, enabled):
    """Give each slice private scratch space independently of progress reporting."""
    if os.name != "posix" or not ("--slice" in command or "--export-gcode" in command):
        yield command, None, None
        return
    with tempfile.TemporaryDirectory(prefix="fjord3d-progress-") as tmp:
        env = dict(os.environ, TMPDIR=tmp, FJORD3D_SLICE_SCRATCH=tmp)
        if not enabled or "--slice" not in command:
            yield command, env, None
            return
        path = Path(tmp) / "progress.fifo"
        try:
            os.mkfifo(path, 0o600)
            fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            yield command, env, None
            return
        try:
            yield [command[0], "--pipe", str(path), *command[1:]], env, Progress(Path(tmp), fd)
        finally:
            os.close(fd)
