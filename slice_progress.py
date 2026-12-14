"""Bambu Studio reports stages over a FIFO and layers in its private G-code stream."""
from contextlib import contextmanager
import json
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


class Progress:
    def __init__(self, directory: Path, pipe: int):
        self.directory = directory
        self.pipe = pipe
        self.buffer = b""
        self.data = {}
        self.last = {}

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
                    stream.seek(max(0, os.fstat(stream.fileno()).st_size - 256 * 1024))
                    markers = _LAYER.findall(stream.read(256 * 1024))
            except OSError:
                continue  # Studio renames the temporary file during export.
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
    """Keep normal CLI behaviour for non-slicing commands and platforms without FIFOs."""
    if not enabled or os.name != "posix" or "--slice" not in command:
        yield command, None, None
        return
    with tempfile.TemporaryDirectory(prefix="fjord3d-progress-") as tmp:
        path = Path(tmp) / "progress.fifo"
        try:
            os.mkfifo(path, 0o600)
            fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        except OSError:
            yield command, None, None
            return
        try:
            yield [command[0], "--pipe", str(path), *command[1:]], dict(os.environ, TMPDIR=tmp), Progress(Path(tmp), fd)
        finally:
            os.close(fd)
