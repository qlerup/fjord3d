"""Opt-in H3C region routing and streamed checks of Studio's final toolpaths."""

import json
import math
import re
import zipfile
from collections import defaultdict

H3C = "Bambu Lab H3C"
WALL = "wall_filament"
SOLID = "solid_infill_filament"
SPARSE = "sparse_infill_filament"
SUPPORT = "support_filament"
INTERFACE = "support_interface_filament"
LABELS = {WALL: "Vægge", SOLID: "Top og bund", SPARSE: "Infill", SUPPORT: "Support", INTERFACE: "Kontaktlag"}
FEATURES = {
    "Inner wall": WALL,
    "Outer wall": WALL,
    "Overhang wall": WALL,
    "Top surface": SOLID,
    "Bottom surface": SOLID,
    "Internal solid infill": SOLID,
    "Sparse infill": SPARSE,
    "Support": SUPPORT,
    "Support transition": SUPPORT,
    "Support interface": INTERFACE,
}
TOL = 0.0005
COMBINATION = (
    "Slå Infill combination fra i Styrke. Bambu Studio samordner allerede lagene ved blandede dyser."
)
CONFLICT = "Dysevalg pr. printområde kræver fordeling på samme model. Behold maling og objektvalg ved at slå dysevalg fra."
NO_MATCH = "Vælg en H3C under Opsætning. Brug kun profilen, eller bekræft spoler og dyser på en tilsluttet printer."
INVALID = "Kunne ikke kontrollere dyser og bevægelser i den færdige G-kode."
NUMBER = re.compile(rb"([XYZE])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
TOOL = re.compile(rb"T(\d+)\b")
MOVES = {b"G0", b"G1", b"G2", b"G3", b"G387"}


def profile_limits(machine):
    """Use each diameter's installed preset, including inherited values."""
    try:
        low, high = (float(machine[key][0]) for key in ("min_layer_height", "max_layer_height"))
        if 0 < low <= high < 2:
            return [low, high]
    except (IndexError, KeyError, TypeError, ValueError):
        pass
    return None


def enabled(value):
    return str(value).strip().lower() in {"1", "true", "on"}


def validate(plan, selected, machines, overrides):
    """Derive every dimension and limit again from trusted machine presets."""
    roles, rows = plan["roles"], plan["rows"]
    if not roles or roles[WALL] != 1 or any(k in plan for k in ("paint", "layout")):
        raise ValueError(CONFLICT)
    if not isinstance(selected, dict) or set(selected) != set(LABELS):
        raise ValueError("Vælg en dysestørrelse til hvert aktivt printområde.")
    for row in rows:
        printer = machines[row["machine"]]
        if printer["model"] != H3C or not row.get("slot"):
            raise ValueError(NO_MATCH)
        limits = printer.get("layer_limits")
        if not limits:
            raise ValueError(f"Mangler laggrænser for dysen på {row['diameter']} mm.")
        row["layer_limits"] = limits
    for role, index in roles.items():
        if selected[role] != rows[index - 1]["diameter"]:
            raise ValueError(f"{LABELS[role]} passer ikke til den bekræftede dysestørrelse.")
    plan["nozzle_regions"] = selected
    check_settings(plan, overrides)


def check_settings(plan, settings):
    if len(set(plan["nozzle_regions"].values())) > 1 and enabled(settings.get("infill_combination")):
        raise ValueError(COMBINATION)
    for key in ("layer_height", "initial_layer_print_height"):
        if key in settings:
            height = float(settings[key])
            _height(plan["rows"][0], height, "Første lag" if key != "layer_height" else "Vægge")


def _height(row, height, area):
    low, high = row["layer_limits"]
    if not low - TOL <= height <= high + TOL:
        raise ValueError(
            f"{area} bruger {height:g} mm lag. Profilen til {row['diameter']} mm tillader "
            f"{low:g}–{high:g} mm. Vælg en anden laghøjde eller dyse."
        )


class Paths:
    """Track actual T commands, extrusion and machine Z, including both tower legs.

    Studio describes bead height per feature. It can span several wall layers.
    The Z difference between two consecutive G-code moves is usually a travel
    or a hop and cannot be used as the extruded height.
    """

    def __init__(self, plan):
        self.rows, self.roles = plan["rows"], plan["roles"]
        self.active = False
        self.relative = False
        self.relative_e = False
        self.axes = {b"X": 0.0, b"Y": 0.0, b"Z": 0.0, b"E": 0.0}
        self.tool = None
        self.feature = ""
        self.z_label = self.height = None
        self.highest = 0.0
        self.transfer_z = 0.0
        self.last_tower = None
        self.wiping = self.in_tower = False
        self.heights = defaultdict(set)
        self.used = set()
        self.switches = self.tower_trips = self.travel = 0
        self.min_hop = None
        self.scraping = False
        self.lowered = False
        self.scrapes = []
        self.bounds = {tower: [math.inf, math.inf, -math.inf, -math.inf] for tower in (True, False)}

    def annotation(self, line):
        if line == b"; CHANGE_LAYER":
            self.active = True
            self.height = self.z_label = None
            self.feature = ""
        elif line.startswith(b"; FEATURE: "):
            self.feature = line[11:].decode("ascii", "replace")
        elif line == b"; MACHINE_END_GCODE_START":
            self.active = False
        elif line.startswith(b"; Z_HEIGHT: "):
            self.z_label = float(line[12:])
        elif line.startswith(b"; LAYER_HEIGHT: "):
            self.height = round(float(line[16:]), 4)
        elif line in (b"; WIPE_TOWER_START", b"; WIPE_TOWER_END"):
            self.in_tower = line.endswith(b"START")
            self.scraping = False
        elif line == b"; CP TOOLCHANGE SIDE SCRAPE":
            self.scraping = self.in_tower and self.feature == "Prime tower"
        elif line in (b"; WIPE_START", b"; WIPE_END"):
            self.wiping = line.endswith(b"START")

    def change(self, tool):
        if self.active and self.highest and self.tool != tool:
            if not 0 <= tool < len(self.rows):
                raise ValueError("Ukendt værktøj i G-koden. Kontrollér fordelingen.")
            hop = self.axes[b"Z"] - self.highest
            if hop <= TOL:
                raise ValueError(f"Der mangler Z-hop ved skift til F{tool + 1} ved Z {self.highest:g} mm.")
            self.min_hop = round(hop, 4) if self.min_hop is None else min(self.min_hop, round(hop, 4))
            self.switches += 1
        self.tool = tool

    def deposit(self, z, x, y):
        if (
            self.tool is None
            or self.tool >= len(self.rows)
            or self.z_label is None
            or abs(z - self.z_label) > TOL
        ):
            raise ValueError(INVALID)
        tower = self.in_tower or self.feature == "Prime tower"
        box = self.bounds[tower]
        box[0] = min(box[0], x, self.axes[b"X"])
        box[1] = min(box[1], y, self.axes[b"Y"])
        box[2] = max(box[2], x, self.axes[b"X"])
        box[3] = max(box[3], y, self.axes[b"Y"])
        if self.last_tower is not None and self.last_tower != tower:
            if self.transfer_z < self.highest + TOL:
                raise ValueError(f"Der mangler Z-hop på vej til eller fra rensetårnet ved Z {z:g} mm.")
            self.tower_trips += 1
        self.last_tower = tower
        self.transfer_z = 0.0
        self.highest = max(z, self.highest)
        role = FEATURES.get(self.feature)
        if tower or not role:
            return
        expected = self.roles[role]
        if self.tool + 1 != expected:
            raise ValueError(f"{LABELS[role]} bruger F{self.tool + 1} ved Z {z:g} mm. Du valgte F{expected}.")
        if not self.height:
            raise ValueError(INVALID)
        _height(self.rows[self.tool], self.height, LABELS[role])
        self.used.add(self.tool)
        self.heights[role].add(self.height)

    def line(self, line):
        line = line.strip()
        if line.startswith(b";"):
            self.annotation(line)
            return
        code = line.partition(b";")[0].strip()
        if not code:
            return
        cmd = code.split(None, 1)[0]
        if cmd in (b"G90", b"G91"):
            self.relative = cmd == b"G91"
        elif cmd in (b"M82", b"M83"):
            self.relative_e = cmd == b"M83"
        elif tool := TOOL.fullmatch(cmd):
            self.change(int(tool[1]))
        elif self.active and cmd.startswith(b"T"):
            raise ValueError(INVALID)
        elif cmd in MOVES or cmd == b"G92":
            start_z, start_e = self.axes[b"Z"], self.axes[b"E"]
            x, y = self.axes[b"X"], self.axes[b"Y"]
            xy = cmd in (b"G2", b"G3") and (b"I" in code or b"J" in code)
            for key, raw in NUMBER.findall(code):
                value = float(raw)
                relative = self.relative_e if key == b"E" else self.relative
                if relative and cmd != b"G92":
                    value += self.axes[key]
                if not math.isfinite(value):
                    raise ValueError(INVALID)
                xy |= key in (b"X", b"Y") and value != self.axes[key]
                if key == b"Z" and cmd == b"G92" and self.active:
                    raise ValueError(INVALID)
                self.axes[key] = value
            if not self.active or cmd == b"G92":
                return
            z = self.axes[b"Z"]
            low = min(z, start_z) < self.highest - TOL
            if (
                low
                and not xy
                and not self.lowered
                and self.scraping
                and cmd == b"G1"
                and self.axes[b"E"] == start_e
                and 0 < z < start_z
                and self.highest - z <= 1.5 + TOL
            ):
                self.lowered = True
                return
            # Studio deliberately wipes upwards against the OUTSIDE of
            # the tower. Bound the exact segment and check final XY bounds.
            if (
                low
                and self.lowered
                and self.scraping
                and cmd == b"G1"
                and xy
                and self.z_label
                and abs(z - self.z_label) <= TOL
                and z >= self.highest - TOL
                and start_z < z
                and self.axes[b"E"] == start_e
                and math.hypot(self.axes[b"X"] - x, self.axes[b"Y"] - y) <= 2.01
            ):
                self.scrapes.append((x, y, self.axes[b"X"], self.axes[b"Y"]))
                self.lowered = False
                low = False
            if xy and self.scraping and math.hypot(self.axes[b"X"] - x, self.axes[b"Y"] - y) > 0.01:
                self.scraping = False
            if low:
                raise ValueError(
                    f"Bevægelse ved Z {min(z, start_z):g} mm efter et lag på {self.highest:g} mm. "
                    "Risiko for at ramme modellen eller rensetårnet. Vælg andre dyser."
                )
            if xy and self.axes[b"E"] > start_e + 1e-8 and not self.wiping:
                self.deposit(z, x, y)
            elif xy:
                self.transfer_z = max(self.transfer_z, min(z, start_z))
                self.travel += 1

    def result(self):
        if self.lowered:
            raise ValueError(INVALID)
        x0, y0, x1, y1 = self.bounds[False]
        left, front, right, back = self.bounds[True]
        for x, y, u, v in self.scrapes:
            outside = max(x, u) < x0 or min(x, u) > x1 or max(y, v) < y0 or min(y, v) > y1
            if not outside or not (left - 3 <= u <= right + 3 and front - 3 <= v <= back + 3):
                raise ValueError("Afstrygning ved rensetårnet ligger for tæt på modellen. Flyt modellen.")
        missing = set(range(len(self.rows))) - self.used
        if missing or WALL not in self.heights or self.switches < len(self.rows) - 1:
            names = ", ".join(f"F{i + 1}" for i in sorted(missing))
            raise ValueError(
                f"Mangler bekræftede printbevægelser for {names or 'væggene'}. Kontrollér fyld og support."
            )
        regions = []
        for role, name in LABELS.items():
            n = self.roles[role]
            row = self.rows[n - 1]
            regions.append(
                {
                    "name": name,
                    "filament": n,
                    "slot": row["slot"],
                    "diameter": row["diameter"],
                    "color": row["color"],
                    "heights": sorted(self.heights[role]),
                }
            )
        return {
            "regions": regions,
            "switches": self.switches,
            "min_hop": self.min_hop,
            "tower_trips": self.tower_trips,
            "travels": self.travel,
        }


def verify(archive, plan, check=None):
    """Verify final bytes in the file to be published, without loading G-code into memory."""
    with zipfile.ZipFile(archive) as project:
        config = json.loads(project.read("Metadata/project_settings.config"))
        check_settings(plan, config)
        groups = [int(g) for g in config.get("filament_nozzle_map", [])]
        if groups != [r["slot"] - 1 for r in plan["rows"]]:
            raise ValueError("Bambu Studio ændrede den valgte dysefordeling.")
        if [c.upper() for c in config.get("filament_colour", [])] != [r["color"] for r in plan["rows"]]:
            raise ValueError("Farverne i printfilen passer ikke til de valgte filamenter.")
        diameters = [float(r["diameter"]) for r in plan["rows"]]
        if (
            [float(d) for d in config.get("extruder_nozzle_diameter", [])] != diameters
            or len(set(diameters)) > 1
            and [float(d) for d in config.get("filament_diameter_map", [])] != diameters
        ):
            raise ValueError("Dysestørrelserne i printfilen passer ikke til de valgte dyser.")
        paths = Paths(plan)
        with project.open("Metadata/plate_1.gcode") as code:
            for index, line in enumerate(code):
                if check and index % 32768 == 0:
                    check()
                paths.line(line)
        return paths.result()
